import { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'
import Documents from './Documents.jsx'
import Inspector from './Inspector.jsx'
import Ask from './Ask.jsx'
import Team from './Team.jsx'

function useRoute() {
  const [h, set] = useState(location.hash)
  useEffect(() => { const f = () => set(location.hash); addEventListener('hashchange', f); return () => removeEventListener('hashchange', f) }, [])
  const [path, qs] = h.replace(/^#\/?/, '').split('?')
  return { parts: path.split('/').filter(Boolean), q: new URLSearchParams(qs || '') }
}

export default function App() {
  const { parts, q } = useRoute()
  const [me, setMe] = useState(undefined)
  const load = useCallback(() => api('/me').then(setMe).catch(() => setMe(null)), [])
  useEffect(() => { load() }, [load])
  const invite = parts[0] === 'invite' ? parts[1] : null

  if (me === undefined) return <div className="center muted">Loading…</div>
  if (!me) return <Auth onDone={load} invite={invite} />
  if (invite) return <AcceptInvite token={invite} me={me} onDone={load} />
  if (!me.firms.length) return <NewFirm onDone={load} me={me} />

  const all = me.firms.flatMap(f => f.clients.map(c => ({ ...c, firm: f })))
  const clientId = parts[0] === 'c' ? parts[1] : null
  const known = all.find(c => c.id === clientId)
  const firm = known?.firm || me.firms.find(f => f.id === (parts[0] === 'firm' ? parts[1] : null)) || me.firms[0]
  const admin = ['owner', 'admin'].includes(firm.role)
  const view = clientId ? parts[2] || 'documents' : 'team'
  if (!parts.length) {
    if (firm.clients.length) { location.hash = `#/c/${firm.clients[0].id}/documents`; return null }
    location.hash = `#/firm/${firm.id}`; return null
  }

  return (
    <div className="shell">
      <aside>
        <div className="brand">Practice Desk</div>
        <label className="lbl" htmlFor="firm">Firm</label>
        <select id="firm" value={firm.id} onChange={e => {
          const f = me.firms.find(x => x.id === e.target.value)
          location.hash = f.clients.length ? `#/c/${f.clients[0].id}/documents` : `#/firm/${f.id}`
        }}>{me.firms.map(f => <option key={f.id} value={f.id}>{f.name}</option>)}</select>
        <div className="lbl">Clients</div>
        <nav>
          {firm.clients.map(c => <a key={c.id} className={c.id === clientId ? 'on' : ''} href={`#/c/${c.id}/${view === 'ask' ? 'ask' : 'documents'}`}>{c.name}</a>)}
          {!firm.clients.length && <p className="muted small">{admin ? 'No clients yet.' : 'No clients are assigned to you yet.'}</p>}
        </nav>
        {admin && <a className={'teamlink' + (view === 'team' ? ' on' : '')} href={`#/firm/${firm.id}`}>Clients and team</a>}
        <div className="who">
          <div>{me.user.name}</div><div className="muted small">{me.user.email} · {firm.role}</div>
          <button className="link" onClick={async () => { await api('/logout', { method: 'POST' }); location.hash = ''; setMe(null) }}>Sign out</button>
        </div>
      </aside>
      <main>
        {clientId && !known && <div className="empty"><h2>Page not found</h2><p>This link does not exist, or your account does not have access to it.</p><a href="#/">Go to my clients</a></div>}
        {known && <>
          <header className="top">
            <div><div className="muted small">{firm.name}</div><h1>{known.name}</h1></div>
            <div className="tabs">
              <a className={view !== 'ask' ? 'on' : ''} href={`#/c/${clientId}/documents`}>Documents</a>
              <a className={view === 'ask' ? 'on' : ''} href={`#/c/${clientId}/ask`}>Ask</a>
            </div>
          </header>
          {/* key = client: switching clients discards every piece of the previous client's state */}
          {view === 'documents' && <Documents key={clientId} clientId={clientId} admin={admin} canDelete={firm.role !== 'client'} demo={me.demoMode && admin} />}
          {view === 'doc' && <Inspector key={parts[3]} clientId={clientId} docId={parts[3]} q={q} />}
          {view === 'ask' && <Ask key={clientId} clientId={clientId} clientName={known.name} />}
        </>}
        {view === 'team' && admin && <Team key={firm.id} firm={firm} me={me} onChange={load} />}
        {view === 'team' && !admin && <div className="empty"><h2>Nothing to manage here</h2><p>Choose a client on the left.</p></div>}
      </main>
    </div>
  )
}

export function useAction() {
  const [busy, setBusy] = useState(false), [err, setErr] = useState('')
  const run = async fn => { setBusy(true); setErr(''); try { return await fn() } catch (e) { setErr(e.message) } finally { setBusy(false) } }
  return [run, busy, err, setErr]
}

function Auth({ onDone, invite }) {
  const [mode, setMode] = useState(invite ? 'signup' : 'login')
  const [f, setF] = useState({ email: '', password: '', name: '', firm_name: '' })
  const [inv, setInv] = useState(null)
  const [run, busy, err] = useAction()
  useEffect(() => { if (invite) api('/invites/peek', { method: 'POST', body: { token: invite } }).then(i => { setInv(i); setF(x => ({ ...x, email: i.email })) }).catch(() => setInv({ state: 'unknown' })) }, [invite])
  const inp = (k, label, type = 'text', extra = {}) => <label>{label}<input type={type} required value={f[k]} onChange={e => setF({ ...f, [k]: e.target.value })} {...extra} /></label>
  return (
    <div className="auth">
      <div className="pitch"><div className="brand">Practice Desk</div><h1>Every answer opens the page it came from.</h1>
        <p>Upload a client's bills, notices and agreements. Ask a question and check the exact line that supports it.</p></div>
      <form onSubmit={e => { e.preventDefault(); run(async () => {
        await api(mode === 'login' ? '/login' : '/signup', { method: 'POST', body: mode === 'login' ? { email: f.email, password: f.password } : { ...f, firm_name: invite ? null : f.firm_name } }); await onDone()
      }) }}>
        <h2>{mode === 'login' ? 'Sign in' : invite ? 'Create your account' : 'Set up your practice'}</h2>
        {invite && inv && <p className="note">{inv.state === 'valid' ? `You are invited to ${inv.firm_name}${inv.client_name ? ` for ${inv.client_name}` : ''}. Use ${inv.email}.` : 'This invite is no longer valid. Ask for a new link.'}</p>}
        {mode === 'signup' && inp('name', 'Your name', 'text', { autoComplete: 'name' })}
        {mode === 'signup' && !invite && inp('firm_name', 'Practice name')}
        {inp('email', 'Email', 'email', { autoComplete: 'email' })}
        {inp('password', mode === 'signup' ? 'Password (10 characters or more)' : 'Password', 'password', { minLength: mode === 'signup' ? 10 : 1, autoComplete: mode === 'login' ? 'current-password' : 'new-password' })}
        {err && <p className="error" role="alert">{err}</p>}
        <button disabled={busy}>{mode === 'login' ? 'Sign in' : 'Create account'}</button>
        <button type="button" className="link" onClick={() => setMode(mode === 'login' ? 'signup' : 'login')}>{mode === 'login' ? (invite ? 'Create an account instead' : 'Set up a new practice') : 'I already have an account'}</button>
      </form>
    </div>)
}

function AcceptInvite({ token, me, onDone }) {
  const [inv, setInv] = useState(null)
  const [run, busy, err] = useAction()
  useEffect(() => { api('/invites/peek', { method: 'POST', body: { token } }).then(setInv).catch(() => setInv({ state: 'unknown' })) }, [token])
  if (!inv) return <div className="center muted">Loading…</div>
  const wrong = inv.email && inv.email !== me.user.email
  return <div className="center"><div className="card narrow">
    <h2>{inv.state === 'valid' ? `Join ${inv.firm_name}` : 'This invite cannot be used'}</h2>
    {inv.state !== 'valid' && <p>It is {inv.state}. Ask the firm for a new link.</p>}
    {inv.state === 'valid' && <p>You will join as {inv.role}{inv.client_name ? ` with access to ${inv.client_name}` : ''}.</p>}
    {inv.state === 'valid' && wrong && <p className="error">This invite is for {inv.email}. You are signed in as {me.user.email}.</p>}
    {err && <p className="error" role="alert">{err}</p>}
    <div className="row">{inv.state === 'valid' && !wrong && <button disabled={busy} onClick={() => run(async () => { const r = await api('/invites/accept', { method: 'POST', body: { token } }); await onDone(); location.hash = r.client_id ? `#/c/${r.client_id}/documents` : `#/firm/${r.firm_id}` })}>Accept invite</button>}
      <a href="#/">Not now</a></div></div></div>
}

function NewFirm({ onDone, me }) {
  const [name, setName] = useState('')
  const [run, busy, err] = useAction()
  return <div className="center"><form className="card narrow" onSubmit={e => { e.preventDefault(); run(async () => { await api('/firms', { method: 'POST', body: { name } }); await onDone() }) }}>
    <h2>Welcome, {me.user.name}</h2><p>You are not part of a firm yet. Create your own practice, or open an invite link from your firm.</p>
    <label>Practice name<input required value={name} onChange={e => setName(e.target.value)} /></label>
    {err && <p className="error">{err}</p>}<button disabled={busy}>Create practice</button></form></div>
}
