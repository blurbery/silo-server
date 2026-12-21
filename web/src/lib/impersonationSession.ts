import { areDifferentAccounts } from "@/api/sessionToken";
import { t } from "@/i18n";

const STORED_IMPERSONATION_ADMIN_SESSION_KEY = "impersonation_admin_session";

export interface StoredImpersonationAdminSession {
  accessToken: string;
  refreshToken: string;
  returnPath: string;
}

export function saveStoredImpersonationAdminSession(
  session: StoredImpersonationAdminSession,
): void {
  try {
    localStorage.setItem(STORED_IMPERSONATION_ADMIN_SESSION_KEY, JSON.stringify(session));
  } catch {
    // localStorage is unavailable.
  }
}

export function loadStoredImpersonationAdminSession(): StoredImpersonationAdminSession | null {
  try {
    const rawSession = localStorage.getItem(STORED_IMPERSONATION_ADMIN_SESSION_KEY);
    if (!rawSession) {
      return null;
    }

    const parsed = JSON.parse(rawSession) as Partial<StoredImpersonationAdminSession>;
    if (
      typeof parsed.accessToken !== "string" ||
      typeof parsed.refreshToken !== "string" ||
      typeof parsed.returnPath !== "string"
    ) {
      return null;
    }

    return {
      accessToken: parsed.accessToken,
      refreshToken: parsed.refreshToken,
      returnPath: parsed.returnPath,
    };
  } catch {
    return null;
  }
}

export function clearStoredImpersonationAdminSession(): void {
  try {
    localStorage.removeItem(STORED_IMPERSONATION_ADMIN_SESSION_KEY);
  } catch {
    // localStorage is unavailable.
  }
}

/**
 * Keeps the administrator's session to return to before this tab starts
 * viewing as a user. The refresh token stored for the browser belongs to the
 * last tab that changed the session. When that tab is already viewing as
 * someone, the administrator's own refresh token is in the session it
 * preserved.
 *
 * Throws, changing nothing, when neither is for the access token's account:
 * another account is signed in to this browser, and the administrator could
 * not be returned to. With nothing stored at all, viewing starts with no
 * session to return to.
 */
export function preserveImpersonationAdminSession(
  accessToken: string | null,
  storedRefreshToken: string | null,
  returnPath: string,
): void {
  const stored = [storedRefreshToken, loadStoredImpersonationAdminSession()?.refreshToken].filter(
    (token) => typeof token === "string",
  );
  if (stored.length === 0) return;
  const refreshToken = stored.find(
    (token) => accessToken !== null && !areDifferentAccounts(accessToken, token),
  );
  if (accessToken === null || refreshToken === undefined) {
    throw new Error(t("web.admin.sessions.playback.failure.staleAuthority"));
  }
  saveStoredImpersonationAdminSession({ accessToken, refreshToken, returnPath });
}
