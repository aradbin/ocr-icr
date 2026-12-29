import { useRef } from "react";
import { NavLink, Outlet, useNavigate } from "react-router";
import { type Session, useSession, useSignOut } from "../auth/session";
import { LanguageSwitch } from "../i18n/locale";
import { Text, useText } from "../i18n/Text";
import { navFor } from "./nav";
import { ErrorPanel, Loading, SignInPage } from "./pages";

/** Navigation outside the app (the IdP's logout page); an object so tests can replace it. */
export const browser = {
  leave(url: string): void {
    window.location.assign(url);
  },
};

export function Layout() {
  const session = useSession();
  const hadSession = useRef(false);
  if (session.data) {
    hadSession.current = true;
  }
  if (session.isPending) {
    return <Loading />;
  }
  if (session.isError) {
    return <ErrorPanel error={session.error} retry={() => session.refetch()} />;
  }
  if (session.data === null) {
    return <SignInPage expired={hadSession.current} />;
  }
  return <SignedIn session={session.data} />;
}

function SignedIn({ session }: { session: Session }) {
  const text = useText();
  const navigate = useNavigate();
  const signOut = useSignOut((url) => (url.startsWith("/") ? navigate(url) : browser.leave(url)));
  const roles = session.roles.map((r) => text(`role.${r}`)).join(", ");
  return (
    <div className="shell">
      <a className="skip-link" href="#main">
        <Text id="app.skipToContent" />
      </a>
      <header className="header">
        <span className="brand">
          <Text id="app.name" />
        </span>
        <span className="who">
          <Text id="user.roles" values={{ count: session.roles.length, roles }} />
        </span>
        <LanguageSwitch className="button secondary" />
        <button
          type="button"
          className="button secondary"
          onClick={() => signOut.mutate()}
          disabled={signOut.isPending}
        >
          <Text id="user.signOut" />
        </button>
      </header>
      <nav className="nav" aria-label={text("nav.label")}>
        <NavLink to="/" end>
          <Text id="nav.home" />
        </NavLink>
        {navFor(session).map((item) => (
          <NavLink key={item.to} to={item.to}>
            <Text id={item.label} />
          </NavLink>
        ))}
      </nav>
      <main id="main" className="main">
        {signOut.isError ? <ErrorPanel error={signOut.error} /> : <Outlet context={session} />}
      </main>
    </div>
  );
}
