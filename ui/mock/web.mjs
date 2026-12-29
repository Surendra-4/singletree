// The mock's web: three pages, a search over them, and failures worded as the server words them.
// A query with "nothing" in it finds nothing and one with "!down" finds no search service. A host
// ending in ".internal" is refused and a path ending in "/missing" answers 404. Any other address
// is a page that says where it is.

import { errorInfo } from "./harness.mjs";

const PAGES = new Map([
  [
    "https://docs.example.com/pytest/fixtures",
    {
      title: "How to use fixtures",
      text: "A fixture is a function that sets up what a test needs. Mark it with @pytest.fixture and name it as an argument of a test, which then receives what it returns.\nA fixture that yields runs what follows the yield once the test is over.",
      links: ["https://docs.example.com/pytest/parametrize"],
    },
  ],
  [
    "https://docs.example.com/pytest/parametrize",
    {
      title: "How to parametrize tests",
      text: "Mark a test with @pytest.mark.parametrize to run it once for each set of arguments.",
      links: [],
    },
  ],
  [
    "https://example.org/blog/test-setup",
    {
      title: "Test setup that stays readable",
      text: "Keep a fixture next to the tests that use it until a second file needs it.",
      links: [],
    },
  ],
]);

const done = (output, addresses) => ({
  ok: true,
  output,
  error: null,
  refs: addresses.map((value) => ({ kind: "url", value })),
});
const failed = (kind, message) => ({
  ok: false,
  output: message,
  error: errorInfo(kind, message),
  refs: [],
});

function search({ query, max_results = 5 }) {
  if (query.includes("!down"))
    return failed("search_failed", "The search service did not answer. Go on without searching.");
  if (query.includes("nothing")) return done("No results. Try other words.", []);
  const hits = [...PAGES].slice(0, max_results);
  const lines = hits.flatMap(([url, page], at) => [
    `${at + 1}. ${page.title}`,
    `   ${url}`,
    `   ${page.text.split(".")[0]}.`,
  ]);
  return done(
    [`Web search results for: ${query}`, ...lines].join("\n"),
    hits.map(([url]) => url),
  );
}

function fetchPage({ url }) {
  if (!URL.canParse(url))
    return failed("address_refused", "Only http and https addresses are fetched.");
  const { hostname, pathname } = new URL(url);
  if (hostname.endsWith(".internal")) {
    return failed(
      "address_refused",
      `${hostname} is not on the public web, so it is not fetched. Use a public address.`,
    );
  }
  if (pathname.endsWith("/missing"))
    return failed("http_status", "The address answered 404 Not Found. Use another address.");
  const page = PAGES.get(url) ?? { title: "", text: `The page at ${url}.`, links: [] };
  const first = page.title ? `Web page ${url}, title: ${page.title}` : `Web page ${url}`;
  return done(`${first}\n\n${page.text}`, [url, ...page.links]);
}

/** The tools `web_search` and `web_fetch`. */
export const webTool = (name, args) => (name === "web_search" ? search(args) : fetchPage(args));
