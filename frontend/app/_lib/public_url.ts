/**
 * Absolute public URL for an image stored in site settings (logo_url, og_image_url).
 *
 * Uploaded images are saved as site-relative paths ("/uploads/logo_….png") and served
 * on the public site origin (nginx forwards /uploads/ to the backend), so they are
 * resolved against `siteOrigin` (site_url, or NEXT_PUBLIC_APP_URL). They must not be
 * resolved against the server-side API base: that is http://localhost:8000 inside the
 * container, which crawlers cannot reach. Absolute http(s) URLs are kept as they are;
 * anything else returns null.
 */
export function publicImageUrl(url: string | null | undefined, siteOrigin: string): string | null {
  if (!url) return null;
  try {
    const resolved = new URL(url, siteOrigin);
    return resolved.protocol === "http:" || resolved.protocol === "https:" ? resolved.href : null;
  } catch {
    return null;
  }
}

/**
 * Logo URL for an <img> in the browser, or null if it should not be rendered.
 * Site-relative paths get the same API prefix as other browser requests
 * (api_callout.js): empty in the Docker image, so they stay same-origin.
 */
export function browserLogoUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  if (url.startsWith("/") && !url.startsWith("//")) {
    return `${process.env.NEXT_PUBLIC_API_URL || ""}${url}`;
  }
  return /^https?:\/\//i.test(url) ? url : null;
}
