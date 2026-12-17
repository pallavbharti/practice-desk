// Cookies carry the session. The header proves the request came from this app (CSRF guard).
export class ApiError extends Error { constructor(status, msg) { super(msg); this.status = status } }

export async function api(path, { method = 'GET', body, form } = {}) {
  const r = await fetch('/api' + path, {
    method, credentials: 'same-origin',
    headers: { 'X-Practice-Desk': '1', ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: form || (body ? JSON.stringify(body) : undefined),
  })
  const data = r.status === 204 ? null : await r.json().catch(() => null)
  if (!r.ok) {
    const d = data?.detail
    throw new ApiError(r.status, typeof d === 'string' ? d : Array.isArray(d) ? 'Please check: ' + d.map(x => x.loc?.at(-1)).join(', ') : 'Something went wrong. Please try again.')
  }
  return data
}

export const citeHref = (clientId, c) =>
  `#/c/${clientId}/doc/${c.documentId}?page=${c.page}&boxes=${c.bboxes.map(b => b.page + ':' + b.bbox.join(',')).join(';')}`
