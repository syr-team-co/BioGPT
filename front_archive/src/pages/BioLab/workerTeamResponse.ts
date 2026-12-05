/** Keep API/proxy error pages out of the Specialist team UI. */
export async function readWorkerTeamResponse(response: Response): Promise<any> {
  let payload: any;
  try {
    payload = await response.json();
  } catch {
    throw new Error(
      `HTTP ${response.status}: the server returned an invalid API response. ` +
      'Refresh the Workspace to check the current team; if this persists, check the backend service.',
    );
  }
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new Error(`HTTP ${response.status}: the server returned an invalid API response.`);
  }
  if (!response.ok || payload.code !== 200) {
    throw new Error(
      typeof payload.msg === 'string' && payload.msg.trim()
        ? payload.msg
        : `HTTP ${response.status}: the Specialist team request failed.`,
    );
  }
  return payload;
}
