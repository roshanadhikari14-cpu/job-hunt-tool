// Online job-hunt portal (Vercel). Reads what cloud_sync.py on the PC puts in the Oracle database:
// ready-made pages (JH_PAGES), report PDFs (JH_FILES) and the contact table (JH_CONTACTS, searched with SQL).
// Buttons that are safe online are queued in JH_ACTIONS for the PC; sending and editing emails stay on the PC.
// Settings (Vercel environment): ORACLE_ORDS_URL, ORACLE_USER, ORACLE_PASSWORD, PORTAL_PASSWORD, PORTAL_SECRET.
const crypto = require('crypto');
const zlib = require('zlib');

const ALLOWED = new Set(['/api/auto/done', '/api/auto/watchlist/save', '/api/auto/report', '/api/auto/fresh', '/api/auto/alerts',
  '/api/auto/watchlist', '/api/auto/refresh', '/api/auto/act', '/api/auto/fix', '/api/mark', '/api/outcome']);
const PAGES = { '/api/report': 'report', '/api/research': 'research', '/api/dbc': 'dbc', '/api/mail': 'mail', '/api/run': 'run',
  '/api/auto/health': 'auto_health', '/api/auto/runs': 'auto_runs', '/api/auto/actions': 'auto_actions', '/api/auto/extra': 'auto_extra', '/api/campus': 'campus' };
const TABS = { all: '1=1', ready: "state='ready'", sent: 'sent_at IS NOT NULL', noreply: "state='sent'", replied: "state='replied'",
  bounced: "state IN ('bounced','failed')", pool: "state='pool'", skipped: "state='skipped'" };
const ORDER = {
  replied: 'reply_at DESC NULLS LAST', sent: 'sent_at DESC NULLS LAST', noreply: 'sent_at DESC NULLS LAST', bounced: 'sent_at DESC NULLS LAST',
  ready: 'CASE WHEN opening IS NOT NULL THEN 0 ELSE 1 END, score DESC NULLS LAST',
};
const DEFAULT_ORDER = "CASE WHEN sent_at IS NULL THEN 1 ELSE 0 END, sent_at DESC NULLS LAST, CASE WHEN state='skipped' THEN 1 ELSE 0 END, " +
  "CASE WHEN state='pool' THEN 1 ELSE 0 END, score DESC NULLS LAST";

// ---------- Oracle ----------
function db() {
  const url = String(process.env.ORACLE_ORDS_URL || '').replace(/\/+$/, '').replace(/\/ords$/, '');
  const user = process.env.ORACLE_USER || 'ADMIN';
  return { endpoint: `${url}/ords/${encodeURIComponent(user.toLowerCase())}/_/sql`, auth: 'Basic ' + Buffer.from(`${user}:${process.env.ORACLE_PASSWORD || ''}`).toString('base64') };
}
async function sql(statementText, binds = []) {
  const { endpoint, auth } = db();
  for (let attempt = 0; ; attempt++) {
    try {
      const res = await fetch(endpoint, { method: 'POST', headers: { Authorization: auth, 'Content-Type': 'application/json' },
        body: JSON.stringify({ statementText, binds }), signal: AbortSignal.timeout(20000) });
      if (res.status >= 500 && attempt < 1) continue;
      const j = await res.json();
      const items = j.items || [];
      const bad = items.find((x) => x.errorCode || x.errorMessage);
      if (bad) throw new Error(bad.errorMessage || bad.errorCode);
      return (items[0] && items[0].resultSet && items[0].resultSet.items) || [];
    } catch (e) {
      if (attempt >= 1 || /ORA-/.test(e.message)) throw e;
    }
  }
}
const b = (name, value, data_type = 'VARCHAR2') => ({ name, data_type, value });

const cache = new Map(); // warm instances keep pages for a short while
async function blob(table, name, ttl = 30000) {
  const key = table + ':' + name;
  const hit = cache.get(key);
  if (hit && Date.now() - hit.at < ttl) return hit.buf;
  const rows = await sql(`SELECT part, data FROM ${table} WHERE name = :n ORDER BY part`, [b('n', name)]);
  if (!rows.length) return null;
  const buf = zlib.gunzipSync(Buffer.from(rows.map((r) => r.data || '').join(''), 'base64'));
  cache.set(key, { at: Date.now(), buf });
  return buf;
}

// ---------- sign-in ----------
const sign = (v) => crypto.createHmac('sha256', process.env.PORTAL_SECRET || 'unset').update(v).digest('hex');
function signedIn(req) {
  const c = /(?:^|;\s*)jh=([^;]+)/.exec(req.headers.cookie || '');
  if (!c) return false;
  const [exp, mac] = decodeURIComponent(c[1]).split('.');
  return Number(exp) > Date.now() && mac && crypto.timingSafeEqual(Buffer.from(sign(exp)), Buffer.from(mac.padEnd(64, '0').slice(0, 64)));
}
const LOGIN = (msg = '') => `<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Job Hunt · sign in</title><style>body{margin:0;min-height:100vh;display:grid;place-items:center;font-family:Segoe UI,Arial,sans-serif;background:#0f1733;color:#fff}
form{background:#18224a;padding:32px;border-radius:16px;width:300px;box-shadow:0 10px 40px rgba(0,0,0,.4)}h1{margin:0 0 18px;font-size:22px}
input{width:100%;box-sizing:border-box;padding:12px;border-radius:10px;border:1px solid #33407a;background:#0f1733;color:#fff;font-size:15px}
button{margin-top:14px;width:100%;padding:12px;border:0;border-radius:10px;background:#4f6bff;color:#fff;font-size:15px;font-weight:600;cursor:pointer}
p{color:#ff9b9b;font-size:13px;margin:10px 0 0}</style></head><body><form method="post" action="/login"><h1>Job Hunt</h1>
<input type="password" name="password" placeholder="Password" autofocus required><button>Sign in</button>${msg ? `<p>${msg}</p>` : ''}</form></body></html>`;

async function body(req) {
  if (req.body !== undefined) return typeof req.body === 'string' ? req.body : Buffer.isBuffer(req.body) ? req.body.toString() : JSON.stringify(req.body);
  const chunks = [];
  for await (const c of req) chunks.push(c);
  return Buffer.concat(chunks).toString();
}
const send = (res, code, data, type = 'application/json') => {
  res.statusCode = code;
  res.setHeader('Content-Type', type + (type.startsWith('text') || type === 'application/json' ? '; charset=utf-8' : ''));
  res.setHeader('Cache-Control', 'private, no-store');
  res.end(type === 'application/json' && !Buffer.isBuffer(data) ? JSON.stringify(data) : data);
};

// ---------- contacts, searched in Oracle ----------
async function contacts(q) {
  const where = [TABS[q.get('tab')] || '1=1'];
  const binds = [];
  const text = (q.get('q') || '').trim();
  if (text) {
    where.push('(UPPER(name) LIKE :q OR UPPER(company) LIKE :q OR UPPER(title) LIKE :q OR UPPER(email) LIKE :q)');
    binds.push(b('q', '%' + text.toUpperCase() + '%'));
  }
  for (const col of ['sector', 'reader']) if (q.get(col)) { where.push(`${col} = :${col}`); binds.push(b(col, q.get(col))); }
  const w = where.join(' AND ');
  const page = Math.max(0, parseInt(q.get('page') || '0', 10) || 0);
  const [rows, total] = await Promise.all([
    sql(`SELECT email,name,company,title,location,linkedin,reader,sector,state,reason,opening,role,subject,body,sent_at,error,reply_at,
         reply_text,auto_reply,researched_at,resume FROM jh_contacts WHERE ${w} ORDER BY ${ORDER[q.get('tab')] || DEFAULT_ORDER}
         OFFSET ${page * 50} ROWS FETCH NEXT 50 ROWS ONLY`, binds),
    sql(`SELECT COUNT(*) c FROM jh_contacts WHERE ${w}`, binds),
  ]);
  return { rows, total: (total[0] || {}).c || 0, size: 50 };
}

module.exports = async (req, res) => {
  try {
    const u = new URL(req.url, 'https://x');
    const path = u.pathname;
    if (path === '/login' && req.method === 'POST') {
      const pw = String((req.body && typeof req.body === 'object' && !Buffer.isBuffer(req.body) && req.body.password) ||
        new URLSearchParams(await body(req)).get('password') || '');
      const want = process.env.PORTAL_PASSWORD || '';
      const ok = want && pw.length === want.length && crypto.timingSafeEqual(Buffer.from(pw), Buffer.from(want));
      if (!ok) return send(res, 401, LOGIN('Wrong password.'), 'text/html');
      const exp = String(Date.now() + 30 * 86400000);
      res.setHeader('Set-Cookie', `jh=${encodeURIComponent(exp + '.' + sign(exp))}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${30 * 86400}`);
      res.statusCode = 302;
      res.setHeader('Location', '/');
      return res.end();
    }
    if (path === '/logout') {
      res.setHeader('Set-Cookie', 'jh=; Path=/; Max-Age=0');
      res.statusCode = 302;
      res.setHeader('Location', '/');
      return res.end();
    }
    if (!signedIn(req)) return path.startsWith('/api/') ? send(res, 401, { error: 'Please sign in again.' }) : send(res, 200, LOGIN(), 'text/html');

    if (req.method === 'GET') {
      if (path === '/' || path === '/index.html') {
        const [tpl, data] = await Promise.all([blob('jh_pages', 'template', 300000), blob('jh_pages', 'dashboard')]);
        if (!tpl || !data) return send(res, 503, '<p>The portal has no data yet. It appears after the PC syncs (every 10 minutes).</p>', 'text/html');
        return send(res, 200, tpl.toString().replace('__DATA__', () => data.toString()), 'text/html');
      }
      if (PAGES[path]) {
        const buf = await blob('jh_pages', PAGES[path]);
        return buf ? send(res, 200, buf) : send(res, 200, {});
      }
      if (path === '/api/posts') {
        const buf = (await blob('jh_pages', `posts:${u.searchParams.get('tab') || 'all'}:${u.searchParams.get('page') || 0}`)) ||
          (await blob('jh_pages', 'posts:all:0'));
        return buf ? send(res, 200, buf) : send(res, 200, { list: { rows: [], total: 0, size: 50 } });
      }
      if (path === '/api/dbc/list') return send(res, 200, await contacts(u.searchParams));
      if (path === '/api/jd') return send(res, 200, { jd: 'Job descriptions open on your PC portal.' });
      if (path === '/api/resume') return send(res, 200, { resume: null });
      if (path.startsWith('/reports/')) {
        const f = await blob('jh_files', decodeURIComponent(path.slice(9)), 600000);
        return f ? send(res, 200, f, 'application/pdf') : send(res, 404, 'Report not found', 'text/plain');
      }
      return send(res, 404, { error: 'not found' });
    }
    if (req.method === 'POST') {
      if (!ALLOWED.has(path)) return send(res, 403, { error: 'This works only on your PC portal (it sends or edits emails).' });
      const raw = await body(req);
      await sql('INSERT INTO jh_actions (id, at, path, body) VALUES (:i, :a, :p, :b)',
        [b('i', crypto.randomUUID()), b('a', new Date().toISOString()), b('p', path), b('b', raw || '{}', 'CLOB')]);
      if (path === '/api/auto/watchlist/save') {
        const list = (JSON.parse(raw || '{}').text || '').split('\n').map((l) => l.split('#')[0].trim()).filter(Boolean);
        return send(res, 200, { companies: list, queued: true });
      }
      return send(res, 200, { ok: true, queued: true, done: ['Sent to your PC; it runs within 2 minutes.'] });
    }
    send(res, 405, { error: 'method not allowed' });
  } catch (e) {
    send(res, 500, { error: String(e.message || e).slice(0, 300) });
  }
};
