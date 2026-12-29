import { HouseIcon, LogOutIcon, ScanLineIcon } from "lucide-react";
import { Fragment, useEffect, useRef, useState } from "react";
import { Link, Outlet, useLocation, useMatches, useNavigate } from "react-router";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from "@/components/ui/breadcrumb";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Separator } from "@/components/ui/separator";
import {
  Sidebar,
  SidebarContent,
  SidebarGroup,
  SidebarGroupContent,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarRail,
  SidebarTrigger,
  useSidebar,
} from "@/components/ui/sidebar";
import { type Session, useSession, useSignOut } from "../auth/session";
import { LanguageSwitch } from "../i18n/locale";
import { Text, useText } from "../i18n/Text";
import { type Crumbs, navFor } from "./nav";
import { ErrorPanel, Loading, SignInPage } from "./pages";
import { PageBody } from "./parts";
import { ThemeSwitch } from "./theme";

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
    return (
      <PageBody>
        <ErrorPanel error={session.error} retry={() => session.refetch()} />
      </PageBody>
    );
  }
  if (session.data === null) {
    return <SignInPage expired={hadSession.current} />;
  }
  return <SignedIn session={session.data} />;
}

function SignedIn({ session }: { session: Session }) {
  const navigate = useNavigate();
  const signOut = useSignOut((url) => (url.startsWith("/") ? navigate(url) : browser.leave(url)));
  const matches = useMatches();
  const here = matches.at(-1)?.handle as Crumbs | undefined;
  const work = here?.work === true;
  const [open, setOpen] = useState(!work);
  useEffect(() => setOpen(!work), [work]); // folded on the work screens; the person can unfold it
  return (
    <SidebarProvider open={open} onOpenChange={setOpen}>
      <a
        className="sr-only z-50 rounded-lg bg-background px-3 py-2 text-sm shadow-md focus:not-sr-only focus:absolute focus:top-2 focus:left-2"
        href="#main"
      >
        <Text id="app.skipToContent" />
      </a>
      <Menu session={session} />
      <SidebarInset id="main" className="min-w-0">
        <header className="sticky top-0 z-10 flex h-12 shrink-0 items-center justify-between gap-3 border-b bg-background px-3 md:px-4">
          <div className="flex min-w-0 items-center gap-2">
            <SidebarTrigger className="-ml-1" />
            <Separator
              orientation="vertical"
              className="mr-1 data-vertical:h-4 data-vertical:self-auto"
            />
            <Place crumbs={here?.crumbs ?? []} />
          </div>
          <div className="flex items-center gap-0.5">
            <LanguageSwitch />
            <ThemeSwitch />
            <UserMenu
              session={session}
              busy={signOut.isPending}
              onSignOut={() => signOut.mutate()}
            />
          </div>
        </header>
        {signOut.isError ? (
          <PageBody>
            <ErrorPanel error={signOut.error} />
          </PageBody>
        ) : (
          <Outlet context={session} />
        )}
      </SidebarInset>
    </SidebarProvider>
  );
}

function Menu({ session }: { session: Session }) {
  const text = useText();
  const { pathname } = useLocation();
  const { setOpenMobile } = useSidebar();
  const items = [{ to: "/", label: "nav.home", icon: HouseIcon } as const, ...navFor(session)];
  return (
    <Sidebar variant="floating" collapsible="icon">
      <SidebarHeader>
        <div className="flex h-12 items-center gap-2 overflow-hidden px-2 transition-[padding] duration-200 ease-linear group-data-[collapsible=icon]:px-0">
          <span className="flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary text-primary-foreground">
            <ScanLineIcon className="size-4" />
          </span>
          <span className="truncate text-sm font-medium group-data-[collapsible=icon]:hidden">
            <Text id="app.name" />
          </span>
        </div>
      </SidebarHeader>
      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupContent>
            <nav aria-label={text("nav.label")}>
              <SidebarMenu className="gap-1">
                {items.map(({ to, label, icon: Icon }) => {
                  const active = to === "/" ? pathname === "/" : pathname.startsWith(to);
                  return (
                    <SidebarMenuItem key={to}>
                      <SidebarMenuButton
                        isActive={active}
                        tooltip={text(label)}
                        render={
                          <Link
                            to={to}
                            aria-current={active ? "page" : undefined}
                            onClick={() => setOpenMobile(false)}
                          />
                        }
                      >
                        <Icon />
                        <span>
                          <Text id={label} />
                        </span>
                      </SidebarMenuButton>
                    </SidebarMenuItem>
                  );
                })}
              </SidebarMenu>
            </nav>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>
      <SidebarRail />
    </Sidebar>
  );
}

function Place({ crumbs }: { crumbs: Crumbs["crumbs"] }) {
  const text = useText();
  return (
    <Breadcrumb aria-label={text("ui.place")} className="min-w-0">
      <BreadcrumbList className="flex-nowrap whitespace-nowrap">
        {crumbs.map(({ label, to }, index) => (
          <Fragment key={label}>
            {index > 0 ? <BreadcrumbSeparator className="hidden sm:block" /> : null}
            {to !== undefined ? (
              <BreadcrumbItem className="hidden sm:inline-flex">
                <BreadcrumbLink render={<Link to={to} />}>
                  <Text id={label} />
                </BreadcrumbLink>
              </BreadcrumbItem>
            ) : (
              <BreadcrumbItem>
                <BreadcrumbPage>
                  <Text id={label} />
                </BreadcrumbPage>
              </BreadcrumbItem>
            )}
          </Fragment>
        ))}
      </BreadcrumbList>
    </Breadcrumb>
  );
}

function UserMenu({
  session,
  busy,
  onSignOut,
}: {
  session: Session;
  busy: boolean;
  onSignOut: () => void;
}) {
  const text = useText();
  const names = session.roles.map((r) => text(`role.${r}`));
  const initials = (names[0] ?? "").split(/\s+/).map((word) => [...word][0] ?? "");
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={<Button variant="ghost" size="icon-lg" aria-label={text("user.menu")} />}
      >
        <Avatar className="size-7">
          <AvatarFallback className="text-xs font-medium text-foreground uppercase">
            {initials.slice(0, 2).join("")}
          </AvatarFallback>
        </Avatar>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-56">
        <DropdownMenuGroup>
          <DropdownMenuLabel>
            <Text id="user.roles" values={{ count: names.length, roles: names.join(", ") }} />
          </DropdownMenuLabel>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem disabled={busy} onClick={onSignOut}>
          <LogOutIcon />
          <Text id="user.signOut" />
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
