import { useCallback, useEffect, useRef, useState } from 'react'
import { api, citeHref } from './api.js'
import { useAction } from './App.jsx'

const LABEL = { answered: 'Supported', partial: 'Partly supported', not_found: 'Not found', conflict: 'Sources differ', no_documents: 'Nothing ready' }

export default function Ask({ clientId, clientName }) {
  const [chat, setChat] = useState(null), [msgs, setMsgs] = useState([]), [q, setQ] = useState(''), [doc, setDoc] = useState(''), [docs, setDocs] = useState([]), [chats, setChats] = useState([])
  const [run, busy, err] = useAction()
  const end = useRef()
  const refresh = useCallback(() => { api(`/clients/${clientId}/documents`).then(d => setDocs(d.documents)).catch(() => {}); api(`/clients/${clientId}/chats`).then(setChats).catch(() => {}) }, [clientId])
  useEffect(() => { refresh(); const t = setInterval(refresh, 5000); return () => clearInterval(t) }, [refresh])
  useEffect(() => { if (msgs.length) end.current?.scrollIntoView({ block: 'start' }) }, [msgs.length])
  const ready = docs.filter(d => d.status === 'ready'), waiting = docs.filter(d => ['queued', 'processing'].includes(d.status)).length
  const send = e => { e.preventDefault(); const question = q.trim(); if (question.length < 3) return
    run(async () => { const a = await api(`/clients/${clientId}/ask`, { method: 'POST', body: { question, document_id: doc || null, chat_id: chat } }); setChat(a.chatId); setMsgs(m => [...m, { question, answer: a }]); setQ(''); refresh() }) }
  const open = id => run(async () => { const c = await api(`/clients/${clientId}/chats/${id}`); setChat(id); setMsgs(c.messages) })
  return <section className="ask">
    <div className="thread">
      {!msgs.length && <div className="empty"><h2>Ask about {clientName}</h2><p>Answers use only this client's Ready documents and link to the exact line. Each question stands on its own, so name the goods, party or document you mean.</p></div>}
      {msgs.map((m, i) => <div key={i} ref={i === msgs.length - 1 ? end : null}><div className="q">{m.question}</div><Answer a={m.answer} clientId={clientId} /></div>)}
      <form className="askbar" onSubmit={send}>
        {err && <p className="error" role="alert">{err}</p>}
        <textarea aria-label="Question" rows="2" placeholder="Who supplied our steel, and what is their GSTIN?" value={q} maxLength={600} onChange={e => setQ(e.target.value)} onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey) send(e) }} />
        <div className="row"><select aria-label="Search in" value={doc} onChange={e => setDoc(e.target.value)}><option value="">All {ready.length} ready documents</option>{ready.map(d => <option key={d.id} value={d.id}>{d.filename}</option>)}</select>
          {waiting > 0 && <span className="muted small">{waiting} still processing, not searched yet</span>}
          <button disabled={busy || q.trim().length < 3}>{busy ? 'Searching…' : 'Ask'}</button></div>
      </form>
    </div>
    <div className="past"><div className="row"><div className="lbl">Your past questions</div>{msgs.length > 0 && <button className="link" onClick={() => { setChat(null); setMsgs([]) }}>New chat</button>}</div>
      {chats.map(c => <button key={c.id} className={'link' + (c.id === chat ? ' on' : '')} onClick={() => open(c.id)}>{c.title}</button>)}{!chats.length && <p className="muted small">None yet.</p>}</div>
  </section>
}

function Cite({ c, n, clientId }) {
  return <li id={`c${n}`}><div className="src"><span className="n">{n}</span><b>{c.filename}</b>, page {c.page}{c.label && <span className="muted"> · {c.label}</span>}</div>
    <blockquote>{c.quote}</blockquote>{c.needsReview && <p className="small warn">Unverified reading of a scan or handwriting. Check the original.</p>}
    <div className="row"><a href={citeHref(clientId, c)}>Open the source</a>{c.context && c.context !== c.quote && <details><summary>Surrounding text</summary><p className="ctx">{c.context}</p></details>}</div></li>
}

function Answer({ a, clientId }) {
  const r = a.retrieval
  return <div className="answer">
    <span className={'chip ' + a.status}>{LABEL[a.status]}</span>
    {a.parts.length ? a.parts.map((p, i) => <div key={i} className="part">{a.parts.length > 1 && <div className="muted small">{p.question}</div>}
      <p>{p.text.split('\n').map((t, j) => <span key={j}>{t}<br /></span>)}{p.citations.map(n => <a key={n} className="n" href={citeHref(clientId, a.citations[n - 1])} aria-label={`Source ${n}`}>{n}</a>)}</p>
      {p.closest?.length > 0 && <details><summary>Closest passages (these do not confirm an answer)</summary><ul className="cites">{p.closest.map((c, j) => <Cite key={j} c={c} n="–" clientId={clientId} />)}</ul></details>}</div>) : <p>{a.answer}</p>}
    {a.citations.length > 0 && <ol className="cites">{a.citations.map((c, i) => <Cite key={i} c={c} n={i + 1} clientId={clientId} />)}</ol>}
    {a.distinctions.length > 0 && <div className="diff"><b>{a.distinctions.every(d => d.resolved) ? 'A different rule also exists' : 'The documents differ'}</b>{a.distinctions.map((d, i) => <div key={i}><p>{d.text} {d.why}</p><ul className="cites"><Cite c={d.citation} n={`+${i + 1}`} clientId={clientId} /></ul></div>)}</div>}
    <div className="muted small">{r.cache === 'hit' ? `Reused evidence gathered at ${new Date(r.computedAt).toLocaleTimeString()}` : 'Searched fresh'} · {r.evidenceMs} ms · {r.readyDocuments} documents · index version {r.indexVersion}{r.degraded ? ' · keyword search only' : ''}</div>
  </div>
}
