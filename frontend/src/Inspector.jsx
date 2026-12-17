import { useEffect, useMemo, useState } from 'react'
import { api } from './api.js'
import { Status, TYPE } from './Documents.jsx'

const money = v => v == null ? '–' : Number(v).toLocaleString('en-IN', { minimumFractionDigits: 2 })
const REASON = { handwriting: 'handwriting', pen_overlap: 'pen over print', low_confidence: 'low confidence', not_a_number: 'not a number', not_found: 'not found', tilted_text: 'tilted note', illegible: 'illegible' }

export default function Inspector({ clientId, docId, q }) {
  const [d, setD] = useState(null), [err, setErr] = useState(''), [tab, setTab] = useState(null), [page, setPage] = useState(+q.get('page') || 1), [hot, setHot] = useState(null)
  const linked = useMemo(() => (q.get('boxes') || '').split(';').filter(Boolean).map(s => { const [p, b] = s.split(':'); return { page: +p, bbox: b.split(',').map(Number) } }), [q.get('boxes')])
  useEffect(() => { let t; const load = () => api(`/clients/${clientId}/documents/${docId}`).then(x => { setD(x); if (['queued', 'processing'].includes(x.status)) t = setTimeout(load, 1500) }).catch(e => setErr(e.status === 404 ? 'This document does not exist, or your account does not have access to it.' : e.message)); load(); return () => clearTimeout(t) }, [clientId, docId])
  useEffect(() => { setPage(+q.get('page') || 1); setHot(null) }, [q.get('page'), q.get('boxes')])
  if (err) return <div className="empty"><h2>Page not found</h2><p>{err}</p></div>
  if (!d) return <p className="muted">Loading…</p>
  const pg = d.pages.find(p => p.page === page), ex = d.extraction
  const boxes = hot ? [hot] : linked
  const show = src => src && (setPage(src.page), setHot({ page: src.page, bbox: src.bbox }))
  const tabs = [ex?.invoice && 'Fields', 'Transcription', 'To review', 'History'].filter(Boolean)
  const cur = tab || (linked.length ? 'Transcription' : tabs[0])
  return <section>
    <div className="dochead"><div><a href={`#/c/${clientId}/documents`} className="small">All documents</a><h2>{d.filename}</h2>
      <Status d={d} /> <span className="muted small">{TYPE[d.doc_type] || ''}{d.page_count ? ` · ${d.page_count} pages` : ''}</span></div>
      <div className="row">{ex && <a className="btn" href={`/api/clients/${clientId}/documents/${docId}/export.json`}>Export JSON</a>}<a className="btn" href={`/api/clients/${clientId}/documents/${docId}/file`}>Original file</a></div></div>
    {d.error_message && d.status === 'failed' && <p className="error" role="alert">{d.error_message}</p>}
    <div className="split">
      <div className="viewer">
        <div className="pager"><button className="btn" disabled={page <= 1} onClick={() => { setPage(page - 1); setHot(null) }}>Previous</button><span>Page {page} of {d.page_count || '–'}</span>
          <button className="btn" disabled={page >= d.page_count} onClick={() => { setPage(page + 1); setHot(null) }}>Next</button>
          {pg && <span className="muted small">{{ digital: 'Text layer', ocr: 'Read by OCR', mixed: 'Text layer + OCR', blank: 'Blank page', pending_ocr: 'Waiting for OCR' }[pg.method]}{pg.rotation ? `, rotated ${pg.rotation}°` : ''}</span>}</div>
        {d.page_count ? <div className="sheet"><img alt={`Page ${page} of ${d.filename}`} src={`/api/clients/${clientId}/documents/${docId}/pages/${page}/image`} />
          {pg?.width && <svg viewBox={`0 0 ${pg.width} ${pg.height}`} preserveAspectRatio="none">{boxes.filter(b => b.page === page).map((b, i) => <rect key={i} x={b.bbox[0] - 2} y={b.bbox[1] - 2} width={b.bbox[2] - b.bbox[0] + 4} height={b.bbox[3] - b.bbox[1] + 4} />)}</svg>}</div> : <p className="muted pad">The page preview is not available.</p>}
      </div>
      <div className="panel">
        <div className="tabs small">{tabs.map(t => <button key={t} className={cur === t ? 'on' : ''} onClick={() => setTab(t)}>{t}{t === 'To review' && ex?.warnings.length ? ` (${ex.warnings.length})` : ''}</button>)}</div>
        {cur === 'Fields' && <Fields ex={ex} show={show} />}
        {cur === 'Transcription' && (pg?.text != null ? <Transcript pg={pg} show={show} /> : <p className="muted">This page has not been read yet.</p>)}
        {cur === 'To review' && (ex?.warnings.length ? <ul className="warns">{ex.warnings.map((w, i) => <li key={i}><button className="link" disabled={!w.bbox} onClick={() => show(w)}>{w.page ? `Page ${w.page}` : 'Document'}</button> {w.message}{w.candidates?.length > 0 && <div className="muted small">Possible reading, unverified: “{w.candidates.join(' ')}”</div>}</li>)}</ul> : <p className="muted">Nothing is flagged for review.</p>)}
        {cur === 'History' && <ul className="warns">{d.events.map((e, i) => <li key={i}><b>{{ started: 'Started', stage_done: 'Finished', retry_scheduled: 'Will retry', failed: 'Failed', ready: 'Ready', manual_retry: 'Retry requested' }[e.event]}</b> {e.stage}, attempt {e.attempt} <span className="muted small">{new Date(e.at).toLocaleTimeString()}</span>{e.detail && <div className="muted small">{e.detail}</div>}</li>)}</ul>}
      </div>
    </div>
  </section>
}

function Val({ f, show, fmt }) {
  if (!f) return <span className="muted">–</span>
  if (!f.source) return <span className="chip review">not found</span>
  const t = f.value != null ? (fmt ? fmt(f.value) : f.value) : null
  return <button className={'val' + (f.needs_review ? ' unsure' : '')} onClick={() => show(f.source)} title={`Page ${f.source.page}: ${f.source.text}`}>
    {t ?? <>{f.raw} <span className="small">({REASON[f.reason] || 'unverified'})</span></>}{f.unit ? ` ${f.unit}` : ''}</button>
}

function Fields({ ex, show }) {
  const v = ex.invoice, c = v.check
  return <div>
    <dl>{[['Vendor', v.vendor], ['Vendor GSTIN', v.vendor_gstin], ['Invoice number', v.invoice_number], ['Date', v.date], ['Currency', v.currency], v.original_invoice && ['Original invoice', v.original_invoice]].filter(Boolean).map(([k, f]) => <div key={k}><dt>{k}</dt><dd><Val f={f} show={show} /></dd></div>)}
      {ex.parties.filter(p => p.role !== 'seller').map((p, i) => <div key={i}><dt>{{ bill_to: 'Bill to', ship_to: 'Ship to', manufacturer: 'Manufacturer', gst_registrant: 'GST registrant' }[p.role]}</dt><dd><Val f={p.name} show={show} /></dd></div>)}</dl>
    <div className="scroll"><table className="list num"><thead><tr><th>Description</th><th>Qty</th><th>Unit price</th><th>Amount</th><th>Row check</th></tr></thead>
      <tbody>{v.line_items.map((r, i) => <tr key={i}><td><Val f={r.description} show={show} /></td><td><Val f={r.quantity} show={show} /></td><td><Val f={r.unit_price} show={show} fmt={money} /></td><td><Val f={r.amount} show={show} fmt={money} /></td>
        <td className="small">{{ matched: 'OK', mismatch: <b className="error">Differs</b>, cannot_verify: 'Cannot check' }[r.check]}</td></tr>)}</tbody></table></div>
    <dl className="sum"><div><dt>Sum of rows</dt><dd>{money(c.line_sum)}</dd></div>
      {[['Printed subtotal', v.subtotal], ...v.discounts.map(f => [f.label, f]), ...v.tax.map(f => [f.label, f]), ...v.charges.map(f => [f.label, f]), ['Printed total', v.total]].filter(x => x[1]).map(([k, f], i) => <div key={i}><dt>{k}</dt><dd><Val f={f} show={show} fmt={money} /></dd></div>)}
      <div><dt>Calculated total</dt><dd>{money(c.calculated_total)}</dd></div></dl>
    <p className={c.status === 'mismatch' ? 'error' : 'note'}>{{ matched: 'The printed total matches the rows, tax and charges.', mismatch: `The printed total differs from the calculated total by ${money(c.difference)}. The printed value has not been changed.`, cannot_verify: 'The total could not be checked from this document.' }[c.status]}</p>
  </div>
}

function Transcript({ pg, show }) {
  const C = ({ c }) => !c ? null : <button className={'val' + (c.review ? ' unsure' : '')} title={c.review ? `Unverified: ${REASON[c.review]}` : 'Show on page'} onClick={() => show({ page: pg.page, bbox: c.bbox })}>{c.text}</button>
  return <div className="transcript">{pg.blocks.map((b, i) => b.type === 'table' ?
    <div className="scroll" key={i}><table className="list"><thead><tr>{b.header.map((h, j) => <th key={j}>{h?.text}</th>)}</tr></thead><tbody>{b.rows.map((r, j) => <tr key={j}>{r.map((c, k) => <td key={k}><C c={c} /></td>)}</tr>)}</tbody></table></div> :
    <p key={i}>{b.lines.map((l, j) => <span className="ln" key={j}>{(l.cells || [l]).map((c, k) => <C key={k} c={c} />)}</span>)}</p>)}
    {pg.warnings.some(w => w.code === 'ILLEGIBLE_REGION') && <p className="note">Part of this page is illegible. See the To review tab.</p>}</div>
}
