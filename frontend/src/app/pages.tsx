import type { ReactNode } from "react";
import { isRouteErrorResponse, Link, useOutletContext, useRouteError } from "react-router";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Spinner } from "@/components/ui/spinner";
import { ApiError } from "../api/client";
import { LOGIN_URL, type Session } from "../auth/session";
import { LanguageSwitch } from "../i18n/locale";
import { Text } from "../i18n/Text";
import { navFor } from "./nav";
import { Notice, PageBody, PageTitle } from "./parts";
import { Sessions } from "./Sessions";
import { ThemeSwitch } from "./theme";

export function Loading() {
  return (
    <div
      className="flex min-h-40 flex-1 items-center justify-center text-muted-foreground"
      aria-busy="true"
    >
      <Spinner />
    </div>
  );
}

/** The pages outside the app's frame: one small card, with the language and theme above it. */
function Outside({
  title,
  children,
  action,
}: {
  title: ReactNode;
  children: ReactNode;
  action: ReactNode;
}) {
  return (
    <main className="flex min-h-svh flex-col bg-muted/40">
      <div className="flex h-12 items-center justify-end gap-0.5 px-4">
        <LanguageSwitch />
        <ThemeSwitch />
      </div>
      <div className="flex flex-1 items-center justify-center p-4 pb-24">
        <Card className="w-full max-w-sm">
          <CardHeader>
            <h1>
              <CardTitle>{title}</CardTitle>
            </h1>
            <CardDescription>{children}</CardDescription>
          </CardHeader>
          <CardFooter>
            <a className={buttonVariants({ className: "w-full" })} href={LOGIN_URL}>
              {action}
            </a>
          </CardFooter>
        </Card>
      </div>
    </main>
  );
}

/** A full-page navigation: the backend runs the OIDC flow and returns to "/" (ADR 0026). */
export function SignInPage({ expired = false }: { expired?: boolean }) {
  return (
    <Outside title={<Text id="signIn.title" />} action={<Text id="signIn.button" />}>
      <Text id={expired ? "signIn.expired" : "signIn.body"} />
    </Outside>
  );
}

export function SignedOutPage() {
  return (
    <Outside title={<Text id="signedOut.title" />} action={<Text id="signedOut.again" />}>
      <Text id="signedOut.body" />
    </Outside>
  );
}

export function HomePage() {
  const session = useOutletContext<Session>();
  return (
    <PageBody>
      <PageTitle title={<Text id="home.title" />}>
        <Text id="home.body" />
      </PageTitle>
      <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {navFor(session).map(({ to, label, about, icon: Icon }) => (
          <li key={to}>
            <Link
              to={to}
              className="group block h-full rounded-xl outline-none focus-visible:ring-3 focus-visible:ring-ring/50"
            >
              <Card size="sm" className="h-full transition-colors group-hover:bg-muted/50">
                <CardHeader>
                  <CardTitle className="flex items-center gap-2">
                    <Icon className="size-4 text-muted-foreground" />
                    <Text id={label} />
                  </CardTitle>
                  <CardDescription>
                    <Text id={about} />
                  </CardDescription>
                </CardHeader>
              </Card>
            </Link>
          </li>
        ))}
      </ul>
      <Sessions expiresAt={session.expires_at} />
    </PageBody>
  );
}

export function NotYetPage() {
  return (
    <PageBody>
      <PageTitle title={<Text id="notYet.title" />}>
        <Text id="notYet.body" />
      </PageTitle>
    </PageBody>
  );
}

export function NotFoundPage() {
  return (
    <PageBody>
      <PageTitle title={<Text id="notFound.title" />} />
      <Link className={buttonVariants({ variant: "outline", className: "w-fit" })} to="/">
        <Text id="notFound.home" />
      </Link>
    </PageBody>
  );
}

/** Errors show a reference (the request ID) but never server text or input values. */
export function ErrorPanel({ error, retry }: { error: unknown; retry?: () => void }) {
  const requestId = error instanceof ApiError ? error.requestId : null;
  return (
    <Notice>
      <h2 className="font-medium">
        <Text id="error.title" />
      </h2>
      <p>
        {requestId ? (
          <Text id="error.body" values={{ requestId }} />
        ) : (
          <Text id="error.noReference" />
        )}
      </p>
      {retry ? (
        <Button variant="outline" size="sm" onClick={retry}>
          <Text id="error.retry" />
        </Button>
      ) : null}
    </Notice>
  );
}

export function ErrorPage() {
  const error = useRouteError();
  if (isRouteErrorResponse(error) && error.status === 404) {
    return <NotFoundPage />;
  }
  return (
    <PageBody>
      <ErrorPanel error={error} />
    </PageBody>
  );
}
