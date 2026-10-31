/** Integrate this helper into the existing search submit handler. */
export async function readRouteResponse(response) {
  let body;
  try {
    body = await response.json();
  } catch {
    throw new Error(response.ok
      ? "検索結果の形式を読み取れませんでした。"
      : `リクエストに失敗しました (${response.status})`);
  }
  if (!response.ok) {
    const message = typeof body?.detail === "string" && body.detail.trim()
      ? body.detail
      : `リクエストに失敗しました (${response.status})`;
    throw new Error(message);
  }
  return body;
}
