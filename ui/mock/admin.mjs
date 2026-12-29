// The admin routes of the mock: made-up users on example.com, 90 days of their use, a few
// sessions at work and the sign-in. Everything follows from the time the data was seeded at, so
// that a test and a picture see the same.
//
// The sign-in code is `mock-code`, which works once, as a real one does: open
// /admin#code=mock-code. A reset of the mock makes it good again. With the mock's sign-in through
// an identity provider on (signin.mjs), the person signed in there gets in without a code if their
// address is the admin's, owner@example.com. POST /__mock/admin takes
// {off}, {empty}, {unknown}, {throttle: seconds}, {end_sessions}, {add_run}, {retire: userId} and
// {token}, which answers with a token of its own, for a test to read the numbers with.

const DAY = 86_400_000;
const EMAIL = "owner@example.com";
const CODE = "mock-code";

// Made-up people, nobody's names.
const PEOPLE = (
  "Mina Voss,Teodor Hale,Anouk Brisby,Priya Nandel,Kofi Brandt,Lena Marsh,Ravi Teller," +
  "Noor Haddix,Jonas Pike,Yuki Aldana,Sami Korhal,Ines Quell,Marek Dunlin,Farah Oyel," +
  "Otto Verrin,Celia Thorne,Amir Solberg,Hana Petrak,Luis Ondara,Greta Nyquist,Dewi Lantos," +
  "Felix Amsel,Zara Mboyo,Pavel Irons,Nadia Ferrow,Kenji Harlow,Aisha Varma,Bruno Kest," +
  "Elif Soyer,Tomas Reed,Wren Calloway,Sven Ostrand,Maya Lindqvist,Idris Bell,Olga Demir," +
  "Niko Harju,Tessa Vann,Arun Pillay,Leila Naseri,Hugo Marten"
).split(",");
/** Users without an email, as a script or a benchmark has. */
const SERVICES = ["nightly-bench", "ci-bot"];

const OUTCOMES = ["completed", "failed", "cancelled", "stalled", "budget_exhausted"];
const COUNTS = ["sessions", "runs", ...OUTCOMES, "prompt_tokens", "completion_tokens"];

/** The same numbers every time: mulberry32. */
function random(seed) {
  let state = seed;
  return () => {
    state = (state + 0x6d2b79f5) | 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const nothing = () => Object.fromEntries(COUNTS.map((key) => [key, 0]));
const add = (into, from) => {
  for (const key of COUNTS) into[key] += from[key];
  return into;
};
const dayOf = (ms) => new Date(ms).toISOString().slice(0, 10);

/** One user's use of one day. */
function used(roll, sessions, failing) {
  const day = nothing();
  day.sessions = sessions;
  day.runs = sessions * (1 + Math.floor(roll() * 5));
  for (let run = 0; run < day.runs; run += 1) {
    const r = roll();
    const failed = failing ? 0.3 : 0.02;
    if (r < failed) day.failed += 1;
    else if (r < failed + 0.05) day.stalled += 1;
    else if (r < failed + 0.08) day.cancelled += 1;
    else if (r < failed + 0.09) day.budget_exhausted += 1;
    else day.completed += 1;
    const prompt = 6000 + Math.floor(roll() * 34_000);
    day.prompt_tokens += prompt;
    day.completion_tokens += Math.floor(prompt * (0.04 + roll() * 0.06));
  }
  return day;
}

/** The users, each with a row of days: the one `n` days ago at index `n`. */
function seedUsers(now) {
  const roll = random(7);
  const names = [...PEOPLE, ...SERVICES];
  return names.map((name, i) => {
    const service = SERVICES.includes(name);
    // Signing up has picked up: the later users joined more closely together.
    const joined = service ? 118 : Math.round(116 * (1 - i / (PEOPLE.length - 1)) ** 1.5);
    const keen = i % 13 === 5 ? 0 : 0.08 + roll() * 0.62;
    const days = Array.from({ length: 90 }, (_, ago) => {
      const weekday = new Date(now - ago * DAY).getUTCDay();
      const chance = keen * (weekday === 0 || weekday === 6 ? 0.45 : 1) * (1 - ago / 160);
      // The first day of a new user is one they use it on.
      const comes = ago === joined ? keen > 0 : ago < joined && roll() < chance;
      if (!comes) return nothing();
      // Today is not over yet.
      const sessions = 1 + Math.floor(roll() * (ago === 0 ? 1.6 : 3));
      return used(roll, sessions, ago === 12);
    });
    const slug = name.toLowerCase().replaceAll(" ", ".");
    const count = keen === 0 ? 1 : 1 + Math.floor(roll() * 2.4);
    const keys = Array.from({ length: count }, (_, k) => {
      const hex = Math.floor(roll() * 0xfffff).toString(16);
      return {
        label: k === 0 ? "laptop" : k === 1 ? "ci" : null,
        prefix: `st_${hex.padStart(5, "0")}`,
        created_at: new Date(now - Math.max(0, joined - k * 9) * DAY - 3_600_000).toISOString(),
      };
    });
    return {
      id: `ten_${String(i + 1).padStart(3, "0")}`,
      name,
      email: service ? null : `${slug}@example.com`,
      created_at: new Date(now - joined * DAY - ((i * 37) % 600) * 60_000).toISOString(),
      days,
      keys,
    };
  });
}

export function createAdmin(HttpError) {
  let users = [];
  let now = 0;
  let pinned = false;
  let state = {};
  let live = [];
  let signIns = 0;
  let codeUsed = false;
  const tokens = new Set();

  const clock = () => (pinned ? now : Date.now());

  function reset(at) {
    pinned = at !== undefined;
    now = at ?? Date.now();
    users = seedUsers(now);
    state = { off: false, empty: false, unknown: false, throttle: 0 };
    codeUsed = false;
    tokens.clear();
    // Who is at work: users who have used the server today.
    const working = users.filter((user) => user.days[0].runs > 0 && user.email !== null);
    // How long ago each of them started to wait or run, in seconds.
    const since = [845, 400, 180, 95, 42, 26, 8];
    live = since.slice(0, working.length).map((ago, i) => ({
      session_id: `ses_live_${i + 1}`,
      user_id: working[i].id,
      status: i === 4 || i === 6 ? "queued" : "running",
      since: now - ago * 1000,
    }));
    // One of them is close to the day's limit of tokens.
    const busiest = working[0];
    if (busiest) busiest.days[0].prompt_tokens = 420_000;
  }

  const there = () => (state.empty ? [] : users);
  const atWork = () => (state.empty ? [] : live);
  const active = (user, days) =>
    user.days.slice(0, days).some((day) => day.sessions > 0 || day.runs > 0);
  const joinedAgo = (user) =>
    Math.round((Date.parse(dayOf(now)) - Date.parse(dayOf(Date.parse(user.created_at)))) / DAY);

  function row(user) {
    const month = user.days.slice(0, 30).reduce(add, nothing());
    const last = user.days.findIndex((day) => day.sessions > 0 || day.runs > 0);
    return {
      id: user.id,
      name: user.name,
      email: user.email,
      created_at: user.created_at,
      last_active_day: last < 0 ? null : dayOf(now - last * DAY),
      active_now: atWork().some((session) => session.user_id === user.id),
      sessions: user.days.reduce((sum, day) => sum + day.sessions, 0),
      keys: user.keys.length,
      runs_30d: month.runs,
      tokens_30d: month.prompt_tokens + month.completion_tokens,
    };
  }

  /** A process that only serves the API, and has no number of what others do. */
  function withoutTheNumbers(answer) {
    const none = { slots: null, busy: null, waiting: null };
    const calls = ["model_calls", "model_failures", "model_timeouts"];
    return {
      ...answer,
      models: answer.models.map((model) => ({ ...model, ...none })),
      sandboxes: { ...answer.sandboxes, running: null },
      server: { ...answer.server, store: "memory", schema_version: null, role: "api" },
      since_start: {
        ...answer.since_start,
        ...Object.fromEntries(calls.map((key) => [key, null])),
        first_token_ms_avg: null,
        model_call_ms_avg: null,
      },
    };
  }

  function overview() {
    const all = there();
    const today = all.reduce((sum, user) => add(sum, user.days[0]), nothing());
    const running = atWork().filter((session) => session.status === "running").length;
    const joinedWithin = (days) => all.filter((user) => joinedAgo(user) < days).length;
    const activeWithin = (days) => all.filter((user) => active(user, days)).length;
    return {
      generated_at: new Date(clock()).toISOString(),
      users: {
        total: all.length,
        with_email: all.filter((user) => user.email !== null).length,
        new_today: joinedWithin(1),
        new_7d: joinedWithin(7),
        new_30d: joinedWithin(30),
        active_now: new Set(atWork().map((session) => session.user_id)).size,
        active_today: activeWithin(1),
        active_7d: activeWithin(7),
        active_30d: activeWithin(30),
      },
      sessions: {
        total: all.reduce((sum, user) => sum + row(user).sessions, 0),
        queued: atWork().length - running,
        running,
      },
      today,
      live: atWork().map((session) => ({
        session_id: session.session_id,
        user_id: session.user_id,
        user_name: users.find((user) => user.id === session.user_id)?.name ?? "",
        status: session.status,
        since: new Date(session.since).toISOString(),
      })),
      models: [
        {
          name: "default",
          model: "qwen2.5-coder-7b-instruct-q4_k_m",
          backend: "llamacpp",
          ready: true,
          slots: 4,
          busy: state.empty ? 0 : 4,
          waiting: state.empty ? 0 : 2,
        },
        {
          name: "fast",
          model: "qwen2.5-coder-1.5b-instruct-q8_0",
          backend: "llamacpp",
          ready: true,
          slots: 8,
          busy: state.empty ? 0 : 1,
          waiting: 0,
        },
      ],
      sandboxes: { running: state.empty ? 0 : 9, max: 64 },
      server: {
        version: "0.1.0-mock",
        started_at: new Date(now - 2 * DAY - 3 * 3_600_000).toISOString(),
        store: "postgres",
        schema_version: 9,
        role: "all",
        auth: "api_key",
        retention_days: null,
        daily_limits: { tokens_per_user: 500_000, runs_per_user: 50 },
      },
      since_start: state.empty
        ? {
            requests: 3,
            server_errors: 0,
            rate_limited: 0,
            quota_refused: 0,
            model_calls: 0,
            model_failures: 0,
            model_timeouts: 0,
            first_token_ms_avg: null,
            model_call_ms_avg: null,
          }
        : {
            requests: 182_233,
            server_errors: 3,
            rate_limited: 41,
            quota_refused: 12,
            model_calls: 9120,
            model_failures: 14,
            model_timeouts: 2,
            first_token_ms_avg: 1840,
            model_call_ms_avg: 9200,
          },
    };
  }

  function series(query) {
    const count = Number(query.get("days") ?? 30);
    if (!Number.isInteger(count) || count < 1 || count > 365)
      throw new HttpError(422, "invalid_request", "days must be a whole number from 1 to 365");
    const all = there();
    return {
      days: Array.from({ length: count }, (_, i) => {
        const ago = count - 1 - i;
        const counts = all.reduce((sum, user) => add(sum, user.days[ago] ?? nothing()), nothing());
        return {
          day: dayOf(now - ago * DAY),
          active_users: all.filter((user) => {
            const day = user.days[ago];
            return day !== undefined && (day.sessions > 0 || day.runs > 0);
          }).length,
          new_users: all.filter((user) => joinedAgo(user) === ago).length,
          ...counts,
        };
      }),
    };
  }

  const SORTS = {
    last_active: (user) => user.last_active_day ?? "",
    name: (user) => user.name.toLowerCase(),
    created: (user) => user.created_at,
    runs: (user) => user.runs_30d,
    tokens: (user) => user.tokens_30d,
  };

  function list(query) {
    const sort = query.get("sort") ?? "last_active";
    const order = query.get("order") ?? (sort === "name" ? "asc" : "desc");
    const limit = Number(query.get("limit") ?? 50);
    const offset = Number(query.get("cursor")?.slice(1) ?? 0);
    if (!(sort in SORTS) || !["asc", "desc"].includes(order) || !(limit >= 1 && limit <= 200))
      throw new HttpError(422, "invalid_request", "the list cannot be read like that");
    const words = (query.get("q") ?? "").toLowerCase();
    const all = there().map(row);
    const matching = all.filter(
      (user) =>
        user.name.toLowerCase().includes(words) || user.email?.toLowerCase().includes(words),
    );
    const key = SORTS[sort];
    matching.sort((a, b) => {
      const by = key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : a.id < b.id ? -1 : 1;
      return order === "asc" ? by : -by;
    });
    const next = offset + limit;
    return {
      total: all.length,
      matching: matching.length,
      users: matching.slice(offset, next),
      next_cursor: next < matching.length ? `c${next}` : null,
    };
  }

  function detail(id) {
    const user = there().find((one) => one.id === id);
    if (!user) throw new HttpError(404, "not_found", `There is no user ${id}.`);
    const last = row(user).last_active_day;
    return {
      user: row(user),
      keys: user.keys.map((key) => ({ ...key, last_used_on: last })),
      days: Array.from({ length: 30 }, (_, i) => ({
        day: dayOf(now - (29 - i) * DAY),
        ...user.days[29 - i],
      })),
      today: {
        tokens: user.days[0].prompt_tokens + user.days[0].completion_tokens,
        runs: user.days[0].runs,
      },
    };
  }

  /** What POST /__mock/admin changes. */
  function set({ off, empty, unknown, throttle, end_sessions, add_run, retire, token }) {
    if (off !== undefined) state.off = off;
    if (empty !== undefined) state.empty = empty;
    if (unknown !== undefined) state.unknown = unknown;
    if (throttle !== undefined) state.throttle = throttle;
    if (end_sessions) tokens.clear();
    if (add_run) {
      users[0].days[0].runs += 1;
      users[0].days[0].completed += 1;
    }
    if (retire !== undefined) users = users.filter((user) => user.id !== retire);
    if (token) {
      tokens.add("adm_test");
      return { token: "adm_test" };
    }
    return {};
  }

  /** Why this browser may not sign in without a code; `browser` is null without a provider. */
  function refusedBrowser(browser) {
    if (!browser) return new HttpError(422, "invalid_request", "body.code: Field required");
    if (!browser.person) {
      return new HttpError(401, "unauthorized", "sign in first, or use a sign-in link");
    }
    if (browser.person.email !== EMAIL) {
      return new HttpError(403, "not_admin", "this account may not open the admin page");
    }
    return null;
  }

  /** A request under /v1/admin/: its status, body and headers. */
  function answer(method, path, query, authorization, body, browser) {
    if (state.off) throw new HttpError(404, "not_found", `No route ${method} ${path}.`);
    const route = `${method} ${path.slice("/v1/admin".length)}`;
    if (route === "POST /login") {
      signIns += 1;
      if (state.throttle > 0) {
        throw new HttpError(429, "auth_rate_limited", "too many sign-in attempts", {
          "Retry-After": String(state.throttle),
        });
      }
      if (body?.code === undefined) {
        const refused = refusedBrowser(browser);
        if (refused) throw refused;
      } else {
        if (body.code !== CODE || codeUsed)
          throw new HttpError(401, "invalid_code", "the sign-in code is wrong, used or expired");
        codeUsed = true;
      }
      const token = `adm_${signIns}`;
      tokens.add(token);
      return [200, { token, email: EMAIL, expires_at: expires() }];
    }
    const token = /^Bearer (.+)$/.exec(authorization ?? "")?.[1];
    if (!token || !tokens.has(token)) throw new HttpError(401, "unauthorized", "sign in again");
    if (route === "GET /me") return [200, { email: EMAIL, expires_at: expires() }];
    if (route === "POST /logout") {
      tokens.delete(token);
      return [204, undefined];
    }
    if (route === "GET /overview") {
      const numbers = state.unknown ? withoutTheNumbers(overview()) : overview();
      if (browser) numbers.server = { ...numbers.server, auth: "oidc" };
      return [200, numbers];
    }
    if (route === "GET /series") return [200, series(query)];
    if (route === "GET /users") return [200, list(query)];
    const one = /^GET \/users\/([^/]+)$/.exec(route)?.[1];
    if (one) return [200, detail(decodeURIComponent(one))];
    throw new HttpError(404, "not_found", `No route ${method} ${path}.`);
  }

  const expires = () => new Date(clock() + 12 * 3_600_000).toISOString();

  return { reset, set, answer };
}
