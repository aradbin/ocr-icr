import { isRouteErrorResponse, Link, useOutletContext, useRouteError } from "react-router";
import { ApiError } from "../api/client";
import { LOGIN_URL, type Session } from "../auth/session";
import { LanguageSwitch } from "../i18n/locale";
import { Text } from "../i18n/Text";
import { Sessions } from "./Sessions";

export function Loading() {
  return (
    <p className="centered" aria-busy="true">
      <Text id="app.loading" />
    </p>
  );
}

/** A full-page navigation: the backend runs the OIDC flow and returns to "/" (ADR 0026). */
export function SignInPage({ expired = false }: { expired?: boolean }) {
  return (
    <main className="card centered">
      <h1>
        <Text id="signIn.title" />
      </h1>
      <p>
        <Text id={expired ? "signIn.expired" : "signIn.body"} />
      </p>
      <a className="button" href={LOGIN_URL}>
        <Text id="signIn.button" />
      </a>
      <p>
        <LanguageSwitch />
      </p>
    </main>
  );
}

export function SignedOutPage() {
  return (
    <main className="card centered">
      <h1>
        <Text id="signedOut.title" />
      </h1>
      <p>
        <Text id="signedOut.body" />
      </p>
      <a className="button" href={LOGIN_URL}>
        <Text id="signedOut.again" />
      </a>
      <p>
        <LanguageSwitch />
      </p>
    </main>
  );
}

export function HomePage() {
  const session = useOutletContext<Session>();
  return (
    <section>
      <h1>
        <Text id="home.title" />
      </h1>
      <p>
        <Text id="home.body" />
      </p>
      <p className="muted">
        <Text id="home.sessionEnds" values={{ time: new Date(session.expires_at) }} />
      </p>
      <Sessions />
    </section>
  );
}

export function NotYetPage() {
  return (
    <section>
      <h1>
        <Text id="notYet.title" />
      </h1>
      <p>
        <Text id="notYet.body" />
      </p>
    </section>
  );
}

export function NotFoundPage() {
  return (
    <section>
      <h1>
        <Text id="notFound.title" />
      </h1>
      <Link to="/">
        <Text id="notFound.home" />
      </Link>
    </section>
  );
}

/** Errors show a reference (the request ID) but never server text or input values. */
export function ErrorPanel({ error, retry }: { error: unknown; retry?: () => void }) {
  const requestId = error instanceof ApiError ? error.requestId : null;
  return (
    <section className="card" role="alert">
      <h1>
        <Text id="error.title" />
      </h1>
      <p>
        {requestId ? (
          <Text id="error.body" values={{ requestId }} />
        ) : (
          <Text id="error.noReference" />
        )}
      </p>
      {retry ? (
        <button type="button" className="button" onClick={retry}>
          <Text id="error.retry" />
        </button>
      ) : null}
    </section>
  );
}

export function ErrorPage() {
  const error = useRouteError();
  if (isRouteErrorResponse(error) && error.status === 404) {
    return <NotFoundPage />;
  }
  return <ErrorPanel error={error} />;
}
