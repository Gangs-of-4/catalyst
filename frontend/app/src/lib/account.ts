/**
 * Checks for a new password and email, the same as backend/src/accounts/checks.py, so the owner hears
 * about a problem before sending the form. The server decides. Login doesn't use them: an older
 * account must still get in.
 */

export const MIN_PASSWORD = 8;
export const MAX_PASSWORD = 200;
export const PASSWORD_HINT = `At least ${MIN_PASSWORD} characters. Three or four words work well.`;

const COMMON = new Set(
  (
    "password passw0rd passwd pass qwerty qwertyuiop asdfghjkl zxcvbnm welcome letmein iloveyou admin " +
    "administrator login user test demo guest abc abcd abcdefgh india bharat catalyst clinic doctor " +
    "dentist wholesale"
  ).split(" "),
);

const LABEL = "[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?";
const ATOM = "[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+";
const EMAIL = new RegExp(`^${ATOM}(?:\\.${ATOM})*@(?:${LABEL}\\.)+[A-Za-z][A-Za-z0-9-]*[A-Za-z0-9]$`);

export const validEmail = (email: string) => EMAIL.test(email.trim());

/** Why this can't be a new password, as one sentence, or null when it's fine. */
export function passwordProblem(password: string, email = ""): string | null {
  if (password.length < MIN_PASSWORD) return `Choose a password of at least ${MIN_PASSWORD} characters.`;
  if (password.length > MAX_PASSWORD) return `Choose a password of at most ${MAX_PASSWORD} characters.`;
  if (!/\p{L}/u.test(password)) return "Use some letters in your password too.";
  const low = password.toLowerCase();
  const mail = email.trim().toLowerCase();
  if (mail && (low === mail || low === mail.split("@")[0])) return "Don't use your email as your password.";
  if (new Set(low).size < 4 || COMMON.has(low.replace(/[^\p{L}\p{M}]+$/u, "")))
    return "That password is too easy to guess. Try three or four words together.";
  return null;
}
