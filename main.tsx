import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { ArrowUp, Check, Clock3, Leaf, LoaderCircle, LockKeyhole, MapPin, Plus, ShoppingBag, Sparkles, UtensilsCrossed, X } from 'lucide-react';
import './style.css';

type Item = { id: string; name: string; price: number; quantity: number; line_total: number };
type Cart = { items: Item[]; subtotal: number; delivery_fee: number; total: number; currency: string };
type Message = { role: 'assistant' | 'user'; text: string; calls?: Array<Record<string, unknown>> };
const API = import.meta.env.VITE_API_URL || 'http://127.0.0.1:8000';

function App() {
  const [token, setToken] = useState(localStorage.getItem('twiggy-token') || '');
  const [profile, setProfile] = useState<any>(null);
  const [authMode, setAuthMode] = useState<'login' | 'signup'>('signup');
  const [form, setForm] = useState({ email: '', password: '', city: 'Bengaluru', diet: 'veg', allergens: 'peanut', budget: '500', address: '' });
  const [messages, setMessages] = useState<Message[]>([{ role: 'assistant', text: 'Hey! I’m Genie. Tell me what you’re craving and I’ll find something that fits your preferences.' }]);
  const [cart, setCart] = useState<Cart | null>(null);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conversationId] = useState(() => crypto.randomUUID());
  const feed = useRef<HTMLDivElement>(null);

  const headers = () => ({ 'Content-Type': 'application/json', Authorization: `Bearer ${token}` });
  async function request(path: string, init: RequestInit = {}) {
    const response = await fetch(`${API}${path}`, { ...init, headers: { ...headers(), ...(init.headers || {}) } });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || data.error || 'Request failed');
    return data;
  }
  async function refresh() {
    if (!token) return;
    try { const [p, c] = await Promise.all([request('/api/profile'), request('/api/cart')]); setProfile(p); setCart(c); }
    catch { localStorage.removeItem('twiggy-token'); setToken(''); setProfile(null); }
  }
  useEffect(() => { void refresh(); }, [token]);
  useEffect(() => { feed.current?.scrollTo({ top: feed.current.scrollHeight, behavior: 'smooth' }); }, [messages]);

  async function authenticate(event: React.FormEvent) {
    event.preventDefault(); setError(''); setBusy(true);
    try {
      const url = authMode === 'signup' ? '/api/auth/signup' : '/api/auth/login';
      const body = authMode === 'signup' ? { ...form, budget: Number(form.budget), allergens: form.allergens.split(',').map(x => x.trim()).filter(Boolean) } : { email: form.email, password: form.password };
      const result = await fetch(`${API}${url}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(r => r.json());
      if (!result.token) throw new Error(result.detail || 'Could not sign in');
      localStorage.setItem('twiggy-token', result.token); setToken(result.token); setProfile(result.profile);
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not sign in'); }
    finally { setBusy(false); }
  }

  function listen() {
    const Speech = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    if (!Speech) return setError('Voice input is not supported in this browser');
    const rec = new Speech(); rec.lang = 'en-IN';
    rec.onresult = (e: any) => void send(e.results[0][0].transcript);
    rec.start();
  }
  async function send(text = draft) {
    if (!text.trim() || busy) return;
    setDraft(''); setError(''); setMessages(prev => [...prev, { role: 'user', text }]); setBusy(true);
    try {
      const result = await request('/api/genie/chat', { method: 'POST', body: JSON.stringify({ message: text, conversation_id: conversationId }) });
      let freshCart = result.cart;
      try { freshCart = await request('/api/cart'); } catch { /* Keep the cart snapshot returned with the chat result. */ }
      if (freshCart) setCart(freshCart);
      const reply = typeof result.reply === 'string' && result.reply.trim()
        ? result.reply
        : result.order
          ? `Order placed successfully. Your order number is ${result.order.order_id}.`
          : 'I updated your cart. Please review it before continuing.';
      setMessages(prev => [...prev, { role: 'assistant', text: reply, calls: result.tool_calls }]);
      window.speechSynthesis?.speak(new SpeechSynthesisUtterance(reply));
    } catch (e) {
      let recoveredCart = false;
      try { setCart(await request('/api/cart')); recoveredCart = true; } catch { /* API may be temporarily offline. */ }
      const detail = e instanceof Error ? e.message : 'The chat service is temporarily unavailable.';
      const reply = recoveredCart
        ? `I couldn't get a reply from Genie. I refreshed your cart from the server; review it before retrying so you don't add the same items twice. (${detail})`
        : `I couldn't get a reply from Genie or refresh your cart. Please try Refresh cart before retrying. (${detail})`;
      setMessages(prev => [...prev, { role: 'assistant', text: reply }]);
    }
    finally { setBusy(false); }
  }
  async function addQuantity(item: Item, delta: number) {
    try {
      if (delta < 0 && item.quantity === 1) return;
      if (delta > 0) setCart(await request('/api/cart/items', { method: 'POST', body: JSON.stringify({ dish_id: item.id, quantity: 1 }) }));
      else { await request('/api/cart', { method: 'DELETE' }); setCart({ items: [], subtotal: 0, delivery_fee: 0, total: 0, currency: 'INR' }); }
    } catch (e) { setError(e instanceof Error ? e.message : 'Could not update cart'); }
  }

  if (!token) return <main className="auth-page"><section className="auth-card"><div className="brand-mark"><UtensilsCrossed size={21}/></div><p className="eyebrow">A LITTLE MAGIC, DELIVERED</p><h1>Meet your<br/><em>food Genie.</em></h1><p className="auth-sub">Your cravings, your rules. Tell Genie what sounds good.</p>
    <form onSubmit={authenticate} className="auth-form"><label>Email<input type="email" required value={form.email} onChange={e => setForm({...form,email:e.target.value})} placeholder="you@example.com"/></label><label>Password<input type="password" required minLength={8} value={form.password} onChange={e => setForm({...form,password:e.target.value})} placeholder="At least 8 characters"/></label>
      {authMode === 'signup' && <><div className="form-row"><label>City<input required value={form.city} onChange={e => setForm({...form,city:e.target.value})}/></label><label>Default budget · ₹<input type="number" value={form.budget} onChange={e => setForm({...form,budget:e.target.value})}/></label></div><div className="form-row"><label>Diet<select value={form.diet} onChange={e => setForm({...form,diet:e.target.value})}><option value="veg">Vegetarian</option><option value="jain">Jain</option><option value="eggetarian">Eggetarian</option><option value="nonveg">Non-vegetarian</option></select></label><label>Allergens<input value={form.allergens} onChange={e => setForm({...form,allergens:e.target.value})} placeholder="peanut, dairy"/></label></div><label>Delivery address<input value={form.address} onChange={e => setForm({...form,address:e.target.value})} placeholder="Area or latitude, longitude"/></label></>}
      {error && <p className="error-text">{error}</p>}<button className="primary full" disabled={busy}>{busy ? <LoaderCircle className="spin" size={17}/> : authMode === 'signup' ? 'Create my account' : 'Log in'} <ArrowUp size={17}/></button></form>
      <button className="text-button" onClick={() => setAuthMode(authMode === 'signup' ? 'login' : 'signup')}>{authMode === 'signup' ? 'Already a member? Log in' : 'New to Twiggy? Create account'}</button><div className="secure-note"><LockKeyhole size={13}/> Your diet and allergy profile stays yours</div></section><div className="auth-art"><span className="art-orbit orbit-one"/><span className="art-orbit orbit-two"/><div className="food-emoji">🥘</div><div className="art-caption">Good food.<br/>Good feeling.</div></div></main>;

  return <main className="app-shell"><header className="topbar"><div className="logo"><span className="logo-icon"><UtensilsCrossed size={18}/></span><span>twiggy<span className="logo-dot">.</span></span><span className="genie-tag">GENIE</span></div><div className="top-location"><MapPin size={15}/><span>{profile?.city || 'Choose your city'}</span><span className="top-divider"/><Leaf size={14}/><span>{profile?.diet || 'veg'}</span></div><button className="avatar" title="Sign out" onClick={() => { localStorage.removeItem('twiggy-token'); setToken(''); }}>G</button></header>
  <div className="workspace"><section className="chat-panel"><div className="chat-heading"><div><p className="eyebrow">YOUR PERSONAL FOOD ASSISTANT</p><h2>What sounds <em>good?</em></h2></div><span className="online"><i/> Genie is here</span></div><div className="chat-feed" ref={feed}>{messages.map((m,i)=><div className={`message-row ${m.role}`} key={i}><div className="message-avatar">{m.role === 'assistant' ? <Sparkles size={15}/> : 'Y'}</div><div className="message-content"><div className="bubble">{m.text}</div>{m.calls?.length ? <details className="trace"><summary><span className="trace-pulse"/> {m.calls.length} tools used <span>View trace</span></summary><div className="trace-list">{m.calls.map((call,j)=><div className="trace-item" key={j}><span className="trace-check"><Check size={11}/></span><b>{String(call.tool)}</b><span>{String(call.selected_dish || call.result_count !== undefined ? call.selected_dish || `${call.result_count} matches` : 'completed')}</span></div>)}</div></details> : null}</div></div>)}{busy && <div className="message-row assistant"><div className="message-avatar"><Sparkles size={15}/></div><div className="bubble typing"><i/><i/><i/></div></div>}</div><div className="prompt-chips"><button onClick={listen}>🎤 Speak</button><button onClick={()=>void send('Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I am vegetarian')}>🌶️ Spicy under ₹300</button><button onClick={()=>void send('Find me a Jain meal under ₹400')}>🌿 Jain friendly</button><button onClick={()=>void send('Suggest a quick dinner')}>⚡ Quick dinner</button></div><form className="composer" onSubmit={e=>{e.preventDefault();void send();}}><input value={draft} onChange={e=>setDraft(e.target.value)} placeholder="Tell Genie what you're craving…"/><button disabled={busy || !draft.trim()} aria-label="Send"><ArrowUp size={19}/></button></form><p className="chat-footnote">Genie checks your diet and allergens before anything reaches your cart.</p></section>
  <aside className="cart-panel"><div className="cart-title"><div><p className="eyebrow">YOUR ORDER</p><h3>Cart <span>{cart?.items?.length || 0}</span></h3></div><ShoppingBag size={20}/></div>{cart?.items?.length ? <><div className="cart-restaurant"><span className="restaurant-avatar">🍽</span><div><b>From your restaurant</b><small>Delivery at your address</small></div></div><div className="cart-items">{cart.items.map((item,i)=><div className="cart-item" key={`${item.id}-${i}`}><div className="veg-mark"><span/></div><div className="cart-item-info"><b>{item.name}</b><small>₹{item.price} each</small></div><div className="quantity"><button onClick={()=>void addQuantity(item,-1)} aria-label="Remove one"><X size={12}/></button><span>{item.quantity}</span><button onClick={()=>void addQuantity(item,1)} aria-label="Add one"><Plus size={12}/></button></div><b className="item-total">₹{item.line_total}</b></div>)}</div><div className="bill"><div><span>Subtotal</span><span>₹{cart.subtotal}</span></div><div><span>Delivery</span><span>{cart.delivery_fee ? `₹${cart.delivery_fee}` : 'Free'}</span></div><div className="bill-total"><b>Total</b><b>₹{cart.total}</b></div></div><div className="safe-banner"><LockKeyhole size={14}/><span>Allergen & diet checks passed</span><Check size={14}/></div><p className="confirm-hint"><Clock3 size={13}/> Genie always asks before placing your order.</p></> : <div className="empty-cart"><div className="empty-icon"><ShoppingBag size={25}/></div><h4>Your cart is waiting</h4><p>Tell Genie what you’re in the mood for. We’ll find the right bite.</p><span>Nothing is ordered without your okay.</span></div>}<div className="profile-mini"><div className="profile-avatar"><Leaf size={15}/></div><div><b>Your food profile</b><small>{(profile?.allergens || []).length ? `Avoiding ${(profile.allergens || []).join(', ')}` : 'No allergens listed'} · {profile?.diet}</small></div><span className="profile-budget">₹{profile?.budget}</span></div></aside></div><footer className="app-footer"><span>twiggy genie <span>·</span> made for what you're craving</span><button onClick={async()=>{try{setCart(await request('/api/cart'));}catch{}}}>Refresh cart</button></footer></main>;
}

createRoot(document.getElementById('root')!).render(<React.StrictMode><App/></React.StrictMode>);
