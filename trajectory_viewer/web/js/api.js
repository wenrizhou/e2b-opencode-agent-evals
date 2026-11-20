export function appBasePath(pathname = location.pathname) {
  const value = String(pathname || '');
  const match = value.match(/^(.+\/job\/[^/]+\/expose)(?=\/|$)/);
  const platformBase = match?.[1] || '';
  const suffix = value.slice(platformBase.length);
  return platformBase + (/^\/trajectories(?=\/|$)/.test(suffix) ? '/trajectories' : '');
}

export function appURL(path, pathname = location.pathname) {
  const value = String(path || '');
  if (/^[a-z][a-z\d+.-]*:/i.test(value) || value.startsWith('//')) return value;
  const normalized = value.startsWith('/') ? value : `/${value}`;
  const base = appBasePath(pathname);
  if (!base || normalized === base || normalized.startsWith(`${base}/`)) return normalized;
  return `${base}${normalized}`;
}

export async function fetchJSON(path, options = {}) {
  const response = await fetch(appURL(path), {headers: {'Accept': 'application/json'}, ...options});
  let payload = null;
  try { payload = await response.json(); } catch { payload = null; }
  if (!response.ok) throw new Error(payload?.error || `HTTP ${response.status}`);
  return payload;
}
export function apiURL(path, params = {}) {
  const query = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => { if (value !== undefined && value !== null && value !== '') query.set(key, String(value)); });
  return `${path}?${query.toString()}`;
}
