/**
 * The Content Security Policy for the app (Phase 1 plan §5.14, ADR 0031). nginx sends the same
 * header in production (step 18); `vite preview` sends it here, and scripts/check-dist.mjs checks
 * the build can run under it: no inline scripts or styles, no third-party assets.
 */
export const CSP_DIRECTIVES: Readonly<Record<string, string>> = {
  "default-src": "'none'",
  "script-src": "'self'",
  "style-src": "'self'",
  "img-src": "'self' blob:",
  "font-src": "'self'",
  "connect-src": "'self'",
  "manifest-src": "'self'",
  "base-uri": "'none'",
  "form-action": "'self'",
  "frame-ancestors": "'none'",
  "object-src": "'none'",
  "upgrade-insecure-requests": "",
};

export const CONTENT_SECURITY_POLICY = Object.entries(CSP_DIRECTIVES)
  .map(([name, value]) => (value ? `${name} ${value}` : name))
  .join("; ");
