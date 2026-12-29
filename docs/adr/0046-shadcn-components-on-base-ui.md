# 0046. Build the screens from shadcn/ui components on Base UI

- **Status:** Accepted. The project owner approved the look and asked for shadcn's own components and
  transitions on 2026-12-29.
- **Date:** 2026-12-29
- **Deciders:** project owner (the look and shadcn/ui); agent (the library under it)
- **Related:** ADRs 0030, 0031, 0040; `docs/plans/demo.md`

## Context

The approved design is shadcn/ui's default compact style ("Nova", neutral colours) with a floating sidebar.
shadcn/ui is source code that is copied into the project, not a package. Its components exist on two libraries,
Radix UI and Base UI. The app's Content Security Policy allows no inline `<style>` element (ADR 0031), and that
must not be loosened for looks.

## Options

| | shadcn on Radix UI (`radix-nova`) | **shadcn on Base UI (`base-nova`)** | Keep our own CSS |
|---|---|---|---|
| Licence | MIT | MIT | none |
| `<style>` elements | Added for scroll lock and scroll areas; each needs a nonce, and our pages are static files | **Can be switched off** (`CSPProvider disableStyleElements`) | none |
| Default components and transitions | yes | yes | no |

## Decision

- Base UI 1.9.0, Tailwind CSS 4, Lucide icons and the Geist font. The policy is unchanged.
- The components live in `frontend/src/components/ui/`. Only the ones in use are kept. `components.json` names the
  style, so more can be added the same way.
- Changes made to the copies, to repeat after an update:
  - texts come from the catalogue;
  - no `style=` attribute: the sidebar's widths are classes;
  - the sidebar sets no cookie;
  - `Badge` has the light accent colours (blue, violet, amber, red, green, gray).
- Not used: `sonner` (toasts), which adds a `<style>` element.
- `graceful-fs`, a build tool's dependency, is pinned to 4.2.11 (ISC): later versions are BlueOak-1.0.0, which is
  not on our list.
- The theme (`ocricr.theme`, `light` or `dark`) is kept in `localStorage` beside the language. It is never content.

## Evidence

- `scripts/check-dist.mjs` passes, and every screen ran in Chromium under the production policy, light and dark,
  at desktop and phone width, with no violation reported.
- Licence gate: 0 failing, 0 pending.
- Size, compressed: scripts from 154 KB to 254 KB, styles from 2 KB to 17 KB, Geist 46 KB. It is loaded once from
  the bank's own server.

## Consequences

- What people can see and do is unchanged: same routes, permissions, masking and audited views. An operator still
  sees one field at a time (ADR 0030).
- When settling a field, taking one person's value now saves it at once. Values with a warning still need a
  second confirmation.
- Updates to shadcn/ui are copied by hand, not by Dependabot. Base UI and the other packages are updated as usual.
