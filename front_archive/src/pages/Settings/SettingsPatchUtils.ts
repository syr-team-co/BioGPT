import type { NetworkProxySettings } from '../../apis/type';

/** Saving an unrelated settings panel must not re-send a stale proxy toggle. */
export function proxySettingsPatch(current: NetworkProxySettings, draft: Partial<NetworkProxySettings>) {
  const patch: Partial<NetworkProxySettings> = {};
  for (const key of ['enabled', 'apply_to_workers', 'bypass_hosts'] as const) {
    if (draft[key] !== undefined && JSON.stringify(draft[key]) !== JSON.stringify(current[key])) {
      Object.assign(patch, { [key]: draft[key] });
    }
  }
  if (draft.proxy_url?.trim()) patch.proxy_url = draft.proxy_url.trim();
  return Object.keys(patch).length ? patch : undefined;
}
