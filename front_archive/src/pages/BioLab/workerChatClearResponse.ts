export async function readChatClearResponse(response: Response): Promise<any> {
  const payload = await response.json().catch(() => null);
  if (!response.ok || !payload || payload.code !== 200) {
    const reason = typeof payload?.msg === 'string' && payload.msg.trim()
      ? payload.msg
      : `Clear Specialist chat failed (HTTP ${response.status}). Reload the conversation and check the backend service.`;
    const detail = response.status === 409 && typeof payload?.data?.reason === 'string'
      ? payload.data.reason.trim() : '';
    throw new Error(detail ? `${reason} ${detail}` : reason);
  }
  return payload;
}
