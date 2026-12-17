import { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'
import { useAction } from './App.jsx'

export default function Team({ firm, me, onChange }) {
  const [data, setData] = useState(null), [name, setName] = useState(''), [inv, setInv] = useState({ email: '', role: 'accountant', client_id: '' }), [link, setLink] = useState(null)
  const [run, busy, err] = useAction()
  const base = `/firms/${firm.id}`
  const load = useCallback(() => api(base + '/members').then(setData), [base])
  useEffect(() => { load().catch(() => {}) }, [load])
  const act = fn => run(async () => { await fn(); await load(); await onChange() })
  return <section>
    <header className="top"><div><div className="muted small">{firm.name}</div><h1>Clients and team</h1></div></header>
    {err && <p className="error" role="alert">{err}</p>}
    <div className="cols">
      <form className="card" onSubmit={e => { e.preventDefault(); act(async () => { await api(base + '/clients', { method: 'POST', body: { name } }); setName('') }) }}>
        <h2>Add a client</h2><label>Client name<input required maxLength="100" value={name} onChange={e => setName(e.target.value)} /></label><button disabled={busy}>Add client</button></form>
      <form className="card" onSubmit={e => { e.preventDefault(); act(async () => { const r = await api(base + '/invites', { method: 'POST', body: { ...inv, client_id: inv.client_id || null } }); setLink({ email: inv.email, url: location.origin + r.path }); setInv({ ...inv, email: '' }) }) }}>
        <h2>Invite someone</h2><label>Email<input type="email" required value={inv.email} onChange={e => setInv({ ...inv, email: e.target.value })} /></label>
        <div className="row"><label>Role<select value={inv.role} onChange={e => setInv({ ...inv, role: e.target.value })}><option value="accountant">Accountant</option><option value="client">Client user</option><option value="admin">Admin</option></select></label>
          <label>Client<select required={inv.role === 'client'} value={inv.client_id} onChange={e => setInv({ ...inv, client_id: e.target.value })}><option value="">{inv.role === 'admin' ? 'All clients' : 'Assign later'}</option>{firm.clients.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label></div>
        <button disabled={busy}>Create invite link</button>
        {link && <div className="note">Send this link to {link.email}. It works once, for that email, for 48 hours, and is shown only now.<input readOnly value={link.url} aria-label="Invite link" onFocus={e => e.target.select()} /></div>}</form>
    </div>
    <h2>People</h2>
    {data && <div className="scroll"><table className="list"><thead><tr><th>Name</th><th>Role</th><th>Client access</th><th></th></tr></thead><tbody>{data.members.map(m => <tr key={m.user_id}>
      <td>{m.name}<div className="muted small">{m.email}</div></td><td>{m.role}</td>
      <td>{['owner', 'admin'].includes(m.role) ? 'All clients' : firm.clients.map(c => { const on = m.client_ids.includes(c.id); return <label key={c.id} className="inline"><input type="checkbox" checked={on} disabled={busy} onChange={() => act(() => on ? api(`${base}/clients/${c.id}/members/${m.user_id}`, { method: 'DELETE' }) : api(`${base}/clients/${c.id}/members`, { method: 'POST', body: { user_id: m.user_id } }))} /> {c.name}</label> })}</td>
      <td className="acts">{m.role !== 'owner' && m.user_id !== me.user.id && <button className="link" onClick={() => confirm(`Remove ${m.name} from ${firm.name}?`) && act(() => api(`${base}/members/${m.user_id}`, { method: 'DELETE' }))}>Remove</button>}</td></tr>)}</tbody></table></div>}
    {data?.pendingInvites.length > 0 && <><h2>Open invites</h2><ul className="warns">{data.pendingInvites.map(i => <li key={i.id}>{i.email}, {i.role}, until {new Date(i.expires_at).toLocaleString()} <button className="link" onClick={() => act(() => api(`${base}/invites/${i.id}`, { method: 'DELETE' }))}>Cancel</button></li>)}</ul></>}
  </section>
}
