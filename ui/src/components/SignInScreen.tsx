// What a server that signs people in through an identity provider shows until they are: the
// mark, the name, one button, and under them the way in with a key.

import { loginUrl } from "../api/auth";
import { useApp } from "../state/app";
import { here, holdAdmin, offersAccounts } from "../state/signin";
import { Icon } from "./Icon";
import "./signin.css";

export function SignInScreen({
  provider,
  why,
  onApiKey,
}: {
  provider: string;
  /** What became of the last sign-in, when there is something to say. */
  why: string | null;
  onApiKey: () => void;
}) {
  // The link names the place the person is at, so it follows the address.
  useApp((s) => s.route);

  return (
    <main className="signin">
      <Icon name="harness" size={48} />
      <h1>Singletree</h1>
      {why && <p role="alert">{why}</p>}
      {/* A link: signing in leaves the page for the provider's and comes back to this address. */}
      <a
        className="btn primary"
        href={loginUrl(here(), offersAccounts())}
        onClick={() => holdAdmin(false)}
      >
        Sign in with {provider}
      </a>
      <button type="button" className="link" onClick={onApiKey}>
        Use an API key
      </button>
    </main>
  );
}
