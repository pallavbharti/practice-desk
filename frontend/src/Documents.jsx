import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api.js'
import { useAction } from './App.jsx'

const STAGE = { extraction: 'Reading pages', ocr: 'Reading scan', indexing: 'Indexing', done: '' }
export const TYPE = { invoice: 'Invoice', credit_note: 'Credit note', gst_registration: 'GST registration', register: 'Register', agreement: 'Agreement', notice: 'Notice', other: 'Document' }

export function Status({ d }) {
  const label = { queued: d.error_code ? 'Retry queued' : 'Queued', processing: 'Processing', ready: 'Ready', failed: 'Failed' }[d.status]
  const part = d.status === 'failed' ? `at ${d.stage === 'indexing' ? 'indexing' : 'extraction'}` : d.status === 'ready' ? '' :
    `${STAGE[d.stage]}${d.page_count > 1 && d.stage !== 'indexing' ? ` ${d.pages_done}/${d.page_count}` : ''}`
  return <span><span className={'chip ' + d.status}>{label}</span> <span className="muted small">{part}</span></span>
}

export default function Documents({ clientId, canDelete, demo }) {
  const [data, setData] = useState(null), [results, setResults] = useState([]), [drag, setDrag] = useState(false), [fault, setFault] = useState('')
  const [run, busy, err, setErr] = useAction()
  const input = useRef()
  const load = useCallback(() => api(`/clients/${clientId}/documents`).then(setData).catch(e => setErr(e.message)), [clientId])
  const active = data?.documents.some(d => d.status === 'queued' || d.status === 'processing')
  useEffect(() => { load() }, [load])
  useEffect(() => { if (!active) return; const t = setInterval(load, 1500); return () => clearInterval(t) }, [active, load])

  const upload = files => files.length && run(async () => {
    const form = new FormData()
    for (const f of files) form.append('files', f)
    if (fault) form.append('fault', fault)
    const r = await api(`/clients/${clientId}/documents`, { method: 'POST', form })
    setResults(r.results.filter(x => x.duplicate || x.status === 'rejected')); setFault('')
    input.current.value = ''; await load()
  })
  const act = (path, method) => run(async () => { await api(`/clients/${clientId}/documents/${path}`, { method }); await load() })
  if (!data) return <p className="muted">{err || 'Loading…'}</p>
  const n = k => data.documents.filter(d => (d.mime === 'application/pdf') === (k === 'pdf')).length

  return <section>
    <div className={'drop' + (drag ? ' over' : '')} onDragOver={e => { e.preventDefault(); setDrag(true) }} onDragLeave={() => setDrag(false)} onDrop={e => { e.preventDefault(); setDrag(false); upload([...e.dataTransfer.files]) }}>
      <input ref={input} id="files" type="file" multiple accept=".pdf,.png,.jpg,.jpeg" onChange={e => upload([...e.target.files])} hidden />
      <button disabled={busy} onClick={() => input.current.click()}>{busy ? 'Uploading…' : 'Upload files'}</button>
      <span>or drop them here. PDF, PNG or JPEG, up to {data.limits.fileMb} MB and {data.limits.pages} pages each, {data.limits.batch} at a time.</span>
      <span className="muted small">{n('pdf')}/{data.limits.pdfs} PDFs, {n('img')}/{data.limits.images} images</span>
      {demo && <label className="inline small">Demo: next upload <select value={fault} onChange={e => setFault(e.target.value)}><option value="">works normally</option><option value="extraction_once">fails once while reading</option><option value="indexing_once">fails once while indexing</option></select></label>}
    </div>
    {err && <p className="error" role="alert">{err}</p>}
    {results.map((r, i) => <p key={i} className="note">{r.filename}: {r.message}{r.documentId && <> <a href={`#/c/${clientId}/doc/${r.documentId}`}>Open it</a></>}</p>)}
    {!data.documents.length ? <div className="empty"><h2>No documents yet</h2><p>Upload this client's bills, notices or agreements. Each file becomes searchable as soon as it shows Ready.</p></div> :
      <div className="scroll"><table className="list"><thead><tr><th>File</th><th>Type</th><th>Pages</th><th>Status</th><th>To review</th><th></th></tr></thead>
        <tbody>{data.documents.map(d => <tr key={d.id}>
          <td><a href={`#/c/${clientId}/doc/${d.id}`}>{d.filename}</a>{d.error_message && d.status !== 'ready' && <div className={'small ' + (d.status === 'failed' ? 'error' : 'muted')}>{d.error_message}</div>}</td>
          <td>{TYPE[d.doc_type] || '–'}</td><td>{d.page_count ?? '–'}</td><td><Status d={d} /></td>
          <td>{d.warnings > 0 ? <span className="chip review">{d.warnings}</span> : '–'}</td>
          <td className="acts">{d.retryable && <button className="link" onClick={() => act(d.id + '/retry', 'POST')}>Retry</button>}
            {canDelete && <button className="link" onClick={() => confirm(`Delete ${d.filename}? This cannot be undone.`) && act(d.id, 'DELETE')}>Delete</button>}</td>
        </tr>)}</tbody></table></div>}
  </section>
}
