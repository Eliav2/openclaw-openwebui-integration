declare const __STATUS_TEXT__: Record<string, {en: string; he: string}>;
function language() {
  try {
    return localStorage.getItem("locale") || document.documentElement.lang;
  } catch {
    return document.documentElement.lang;
  }
}
export const locale = /^he(?:-|$)/i.test(language()) ? "he" : "en";
export const direction = () =>
  locale === "he" || document.documentElement.dir === "rtl" ? "rtl" : "ltr";
export const t = (key: string) => __STATUS_TEXT__[key][locale];
