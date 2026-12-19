import { defineRouting } from "next-intl/routing";

import { locales, defaultLocale, type Locale } from "@/lib/locales";

export { localePrefixOf } from "@/lib/locales";

/**
 * The cookie holding the locale the visitor picked.
 *
 * `NEXT_LOCALE` is next-intl's own default name, written client-side by the
 * navigation APIs below, and read back - and written, for a path that names a
 * locale - by `src/middleware.ts`. It is named here rather than left to the
 * default so that every write and the read are the same constant: a divergence
 * between them is invisible - the switch appears to work,
 * because the URL prefix carries the locale for exactly as long as the current
 * page lasts.
 */
export const LOCALE_COOKIE_NAME = "NEXT_LOCALE";

/** A year. The choice is a preference, not a session. */
export const LOCALE_COOKIE_MAX_AGE = 60 * 60 * 24 * 365;

/**
 * One routing configuration, shared by the middleware and the navigation APIs.
 *
 * `localePrefix: "as-needed"` - English, the default, has no prefix; every other
 * locale lives under its own, `/pl/...` and `/de/...`.
 *
 * `localeDetection: false` because it gates the `accept-language` header as well
 * as the cookie, and a visitor with a Polish browser must still be served English
 * at the root until they ask for Polish. The cookie half is therefore kept by hand
 * in `src/middleware.ts`; see the notes there.
 */
export const routing = defineRouting({
  locales,
  defaultLocale,
  localePrefix: "as-needed",
  localeDetection: false,
  localeCookie: { name: LOCALE_COOKIE_NAME, maxAge: LOCALE_COOKIE_MAX_AGE },
});

const regionalAliases = new Map<string, Locale>([
  ["zh-cn", "zh-Hans"],
  ["zh-sg", "zh-Hans"],
  ["zh-tw", "zh-Hant"],
  ["zh-hk", "zh-Hant"],
  ["zh-mo", "zh-Hant"],
]);

/** The script route named by a regional Chinese prefix. */
export function regionalLocaleAlias(segment: string): Locale | undefined {
  return regionalAliases.get(segment.toLowerCase());
}

/** The locale the visitor picked, when this deployment serves it and it is not the default. */
export function pickedLocale(value: string | undefined): Locale | null {
  return value && value !== defaultLocale && (locales as readonly string[]).includes(value)
    ? (value as Locale)
    : null;
}
