const TOKEN_KEY = "codehive-api-token";

/** API Token 只存在浏览器本地；服务端通过 API_TOKEN 环境变量启用校验。 */
export function getApiToken(): string {
  try {
    return window.localStorage.getItem(TOKEN_KEY)?.trim() ?? "";
  } catch {
    return "";
  }
}

export function setApiToken(value: string): void {
  try {
    const token = value.trim();
    if (token) window.localStorage.setItem(TOKEN_KEY, token);
    else window.localStorage.removeItem(TOKEN_KEY);
  } catch {
    /* private mode */
  }
}

let pendingPrompt: Promise<string | null> | null = null;

/** 多个并发请求同时 401 时只弹一次输入框。 */
export async function askApiToken(): Promise<string | null> {
  if (!pendingPrompt) {
    pendingPrompt = Promise.resolve(window.prompt("API Token"))
      .then((value) => {
        const token = value?.trim() ?? "";
        if (token) setApiToken(token);
        return token || null;
      })
      .finally(() => {
        pendingPrompt = null;
      });
  }
  return pendingPrompt;
}
