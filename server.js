/* Ma Cinémathèque — back office : API REST + SQLite + authentification admin */
"use strict";

const express = require("express");
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const { DatabaseSync } = require("node:sqlite");
const { XMLParser } = require("fast-xml-parser");

const PORT = process.env.PORT || 3000;
const DATA_DIR = path.join(__dirname, "data");
const PUBLIC_DIR = path.join(__dirname, "public");
// Préfixe de déploiement derrière un reverse proxy (ex. BASE_PATH=/cinema avec Caddy)
const BASE_PATH = (process.env.BASE_PATH || "").replace(/\/+$/, "");
fs.mkdirSync(DATA_DIR, { recursive: true });
try { fs.chmodSync(DATA_DIR, 0o700); } catch {} // lisible seulement par l'utilisateur du service

/* ---------- Base de données ---------- */

const db = new DatabaseSync(path.join(DATA_DIR, "cinema.db"));
try { fs.chmodSync(path.join(DATA_DIR, "cinema.db"), 0o600); } catch {}
db.exec("PRAGMA journal_mode = WAL;");
db.exec(`
  CREATE TABLE IF NOT EXISTS movies (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    original_title TEXT,
    year INTEGER,
    director TEXT,
    actors TEXT,
    genre TEXT,
    status TEXT NOT NULL DEFAULT 'à voir',
    rating REAL,
    runtime INTEGER,
    poster TEXT,
    notes TEXT,
    external_id TEXT UNIQUE,
    added_at TEXT,
    updated_at TEXT
  );
  CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
`);

const now = () => new Date().toISOString();
const getSetting = (k) => db.prepare("SELECT value FROM settings WHERE key = ?").get(k)?.value ?? null;
const setSetting = (k, v) =>
  db.prepare("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value").run(k, v);

/* ---------- Authentification ---------- */

// Mot de passe : variable d'environnement ADMIN_PASSWORD, ou data/auth.json
// (généré par `npm run set-password -- "motdepasse"`) — jamais stocké en clair.
function loadPasswordHash() {
  const authFile = path.join(DATA_DIR, "auth.json");
  if (fs.existsSync(authFile)) {
    const { salt, hash } = JSON.parse(fs.readFileSync(authFile, "utf8"));
    return { salt, hash };
  }
  if (process.env.ADMIN_PASSWORD) {
    const salt = crypto.randomBytes(16).toString("hex");
    const hash = crypto.scryptSync(process.env.ADMIN_PASSWORD, salt, 64).toString("hex");
    fs.writeFileSync(authFile, JSON.stringify({ salt, hash }), { mode: 0o600 });
    return { salt, hash };
  }
  return null;
}
const passwordAuth = loadPasswordHash();

// Secret de signature des sessions, persisté
const secretFile = path.join(DATA_DIR, "secret.key");
if (!fs.existsSync(secretFile)) fs.writeFileSync(secretFile, crypto.randomBytes(32).toString("hex"), { mode: 0o600 });
const SECRET = fs.readFileSync(secretFile, "utf8").trim();

const sign = (payload) =>
  payload + "." + crypto.createHmac("sha256", SECRET).update(payload).digest("base64url");

function makeSessionToken() {
  const payload = Buffer.from(JSON.stringify({ exp: Date.now() + 12 * 3600 * 1000 })).toString("base64url");
  return sign(payload);
}

function verifySessionToken(token) {
  if (!token || !token.includes(".")) return false;
  const [payload, sig] = token.split(".");
  const expected = crypto.createHmac("sha256", SECRET).update(payload).digest("base64url");
  if (sig.length !== expected.length || !crypto.timingSafeEqual(Buffer.from(sig), Buffer.from(expected))) return false;
  try {
    return JSON.parse(Buffer.from(payload, "base64url").toString()).exp > Date.now();
  } catch {
    return false;
  }
}

function isAdmin(req) {
  const cookies = Object.fromEntries(
    (req.headers.cookie || "").split(";").filter(Boolean).map((c) => {
      const i = c.indexOf("=");
      return [c.slice(0, i).trim(), decodeURIComponent(c.slice(i + 1).trim())];
    })
  );
  return verifySessionToken(cookies.cinema_session);
}

function requireAdmin(req, res, next) {
  if (!passwordAuth) {
    return res.status(503).json({ error: "Aucun mot de passe admin configuré. Définissez ADMIN_PASSWORD ou lancez `npm run set-password`." });
  }
  if (!isAdmin(req)) return res.status(401).json({ error: "Authentification requise." });
  next();
}

/* Limitation des tentatives de connexion : 5 / 15 min / IP */
const loginAttempts = new Map();
function loginRateLimited(ip) {
  const nowMs = Date.now();
  const rec = loginAttempts.get(ip) || { count: 0, reset: nowMs + 15 * 60 * 1000 };
  if (nowMs > rec.reset) { rec.count = 0; rec.reset = nowMs + 15 * 60 * 1000; }
  rec.count++;
  loginAttempts.set(ip, rec);
  return rec.count > 5;
}

/* ---------- Import XML Filmotech ---------- */

const xmlParser = new XMLParser({ ignoreAttributes: false });

function extractPoster(commentaires) {
  const block = (commentaires || "").match(/\[XBMC-POSTERS\]([\s\S]*?)\[\/XBMC-POSTERS\]/);
  const source = block ? block[1] : commentaires || "";
  const url = source.match(/https?:\/\/\S+/);
  return url ? url[0] : "";
}

function mapFilmotechFilm(film) {
  const s = (v) => (v == null ? "" : String(v).trim());
  const filmVu = s(film.FilmVu).toUpperCase() === "OUI";
  const note = Math.min(10, parseFloat(s(film.Note).replace(",", ".")) || 0);
  const acteurs = s(film.Acteurs).split("\n").map((a) => a.trim()).filter(Boolean).join(", ");
  return {
    title: s(film.TitreVF) || s(film.TitreVO) || "Sans titre",
    original_title: s(film.TitreVO),
    year: parseInt(s(film.Annee), 10) || null,
    director: s(film.Realisateurs).split("\n")[0].trim(),
    actors: acteurs,
    genre: s(film.Genre),
    status: filmVu ? "vu" : "à voir",
    rating: note > 0 ? note : null,
    runtime: parseInt(s(film.Duree), 10) || null,
    poster: extractPoster(s(film.Commentaires)),
    notes: s(film.Synopsis),
    external_id: "filmotech-" + (s(film.ID) || encodeURIComponent(s(film.TitreVF))),
  };
}

function importFilmotechXml(xmlText) {
  // Nettoie les caractères de contrôle interdits en XML 1.0 (défaut des exports Filmotech)
  const clean = xmlText.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, "");
  const doc = xmlParser.parse(clean);
  let films = doc?.Filmotech_Films?.Film;
  if (!films) throw new Error("Structure inattendue : <Filmotech_Films><Film> attendu.");
  if (!Array.isArray(films)) films = [films];

  const insert = db.prepare(`
    INSERT INTO movies (id, title, original_title, year, director, actors, genre, status, rating, runtime, poster, notes, external_id, added_at, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(external_id) DO NOTHING
  `);
  let added = 0;
  for (const film of films) {
    const m = mapFilmotechFilm(film);
    const r = insert.run(
      crypto.randomUUID(), m.title, m.original_title, m.year, m.director, m.actors, m.genre,
      m.status, m.rating, m.runtime, m.poster, m.notes, m.external_id, now(), now()
    );
    if (r.changes > 0) added++;
  }
  return { total: films.length, added, skipped: films.length - added };
}

/* ---------- TMDB (clé stockée côté serveur) ---------- */

async function tmdbGet(url) {
  let res = await fetch(url);
  if (res.status === 429) {
    await new Promise((r) => setTimeout(r, 2000));
    res = await fetch(url);
  }
  if (!res.ok) { const e = new Error("TMDB HTTP " + res.status); e.status = res.status; throw e; }
  return res.json();
}

function tmdbKey() {
  return process.env.TMDB_API_KEY || getSetting("tmdb_key");
}

async function tmdbFillMovie(id) {
  const key = tmdbKey();
  if (!key) throw new Error("Clé API TMDB non configurée.");
  const movie = db.prepare("SELECT * FROM movies WHERE id = ?").get(id);
  if (!movie) { const e = new Error("Film introuvable."); e.status = 404; throw e; }

  let url = "https://api.themoviedb.org/3/search/movie?api_key=" + encodeURIComponent(key) +
    "&language=fr-FR&query=" + encodeURIComponent(movie.title);
  if (movie.year) url += "&year=" + movie.year;
  const search = await tmdbGet(url);
  const best = (search.results || [])[0];
  if (!best) return { movie, found: false };

  const det = await tmdbGet("https://api.themoviedb.org/3/movie/" + best.id +
    "?api_key=" + encodeURIComponent(key) + "&language=fr-FR&append_to_response=credits");

  const upd = {
    title: det.title || movie.title,
    original_title: det.original_title || movie.original_title,
    year: (det.release_date || "").slice(0, 4) || movie.year,
    director: (det.credits?.crew || []).filter((c) => c.job === "Director").map((c) => c.name).join(", ") || movie.director,
    actors: (det.credits?.cast || []).slice(0, 6).map((c) => c.name).join(", ") || movie.actors,
    genre: (det.genres || []).map((g) => g.name).join(", ") || movie.genre,
    rating: det.vote_average != null ? Number(det.vote_average.toFixed(1)) : movie.rating,
    runtime: det.runtime || movie.runtime,
    poster: det.poster_path ? "https://image.tmdb.org/t/p/w500" + det.poster_path : movie.poster,
    notes: det.overview || movie.notes,
  };
  db.prepare(`
    UPDATE movies SET title=?, original_title=?, year=?, director=?, actors=?, genre=?, rating=?, runtime=?, poster=?, notes=?, updated_at=?
    WHERE id=?
  `).run(upd.title, upd.original_title, upd.year, upd.director, upd.actors, upd.genre, upd.rating, upd.runtime, upd.poster, upd.notes, now(), id);
  return { movie: db.prepare("SELECT * FROM movies WHERE id = ?").get(id), found: true };
}

/* ---------- Application ---------- */

const app = express();
app.disable("x-powered-by");
app.use((req, res, next) => {
  res.setHeader("X-Content-Type-Options", "nosniff");
  res.setHeader("X-Frame-Options", "DENY");
  res.setHeader("Referrer-Policy", "no-referrer");
  next();
});
app.use(express.json({ limit: "2mb" }));

/* Déploiement sous un sous-chemin (ex. Caddy : /cinema/* -> localhost:3000).
   Les requêtes préfixées sont réécrites sans le préfixe ; tout le reste est redirigé. */
if (BASE_PATH) {
  app.use((req, res, next) => {
    if (req.url === BASE_PATH) return res.redirect(301, BASE_PATH + "/");
    if (req.url === BASE_PATH + "/" || req.url.startsWith(BASE_PATH + "/")) {
      req.url = req.url.slice(BASE_PATH.length) || "/";
      return next();
    }
    res.redirect(301, BASE_PATH + "/");
  });
}

const rowToMovie = (r) => ({ ...r });

app.get("/api/health", (req, res) =>
  res.json({ ok: true, adminConfigured: !!passwordAuth, tmdbConfigured: !!tmdbKey() })
);

app.get("/api/me", (req, res) => res.json({ admin: isAdmin(req) }));

app.post("/api/login", (req, res) => {
  if (!passwordAuth) return res.status(503).json({ error: "Aucun mot de passe admin configuré." });
  const ip = req.socket.remoteAddress || "?";
  if (loginRateLimited(ip)) return res.status(429).json({ error: "Trop de tentatives. Réessayez dans 15 minutes." });
  const { password } = req.body || {};
  const hash = crypto.scryptSync(String(password || ""), passwordAuth.salt, 64);
  const ok = hash.length === Buffer.from(passwordAuth.hash, "hex").length &&
    crypto.timingSafeEqual(hash, Buffer.from(passwordAuth.hash, "hex"));
  if (!ok) return res.status(401).json({ error: "Mot de passe incorrect." });
  // Secure dès qu'un HTTPS passe devant (tunnel Cloudflare, reverse proxy)
  const secure = req.headers["x-forwarded-proto"] === "https" ? "; Secure" : "";
  const cookiePath = BASE_PATH || "/";
  res.setHeader("Set-Cookie",
    `cinema_session=${makeSessionToken()}; HttpOnly; SameSite=Strict;${secure} Path=${cookiePath}; Max-Age=${12 * 3600}`);
  res.json({ ok: true });
});

app.post("/api/logout", (req, res) => {
  res.setHeader("Set-Cookie", `cinema_session=; HttpOnly; SameSite=Strict; Path=${BASE_PATH || "/"}; Max-Age=0`);
  res.json({ ok: true });
});

/* Lecture : publique */
app.get("/api/movies", (req, res) => {
  const rows = db.prepare("SELECT * FROM movies ORDER BY title COLLATE NOCASE").all();
  res.json(rows.map(rowToMovie));
});

app.get("/api/movies/:id", (req, res) => {
  const row = db.prepare("SELECT * FROM movies WHERE id = ?").get(req.params.id);
  if (!row) return res.status(404).json({ error: "Film introuvable." });
  res.json(rowToMovie(row));
});

/* Écriture : admin uniquement */
const FIELDS = ["title", "original_title", "year", "director", "actors", "genre", "status", "rating", "runtime", "poster", "notes"];

app.post("/api/movies", requireAdmin, (req, res) => {
  const m = req.body || {};
  if (!String(m.title || "").trim()) return res.status(400).json({ error: "Le titre est obligatoire." });
  const id = crypto.randomUUID();
  db.prepare(`
    INSERT INTO movies (id, title, original_title, year, director, actors, genre, status, rating, runtime, poster, notes, external_id, added_at, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
  `).run(
    id, String(m.title).trim(), m.original_title || null,
    m.year ? Number(m.year) : null, m.director || null, m.actors || null, m.genre || null,
    m.status === "vu" ? "vu" : "à voir",
    m.rating != null && m.rating !== "" ? Number(m.rating) : null,
    m.runtime ? Number(m.runtime) : null, m.poster || null, m.notes || null,
    m.external_id || null, now(), now()
  );
  res.status(201).json(rowToMovie(db.prepare("SELECT * FROM movies WHERE id = ?").get(id)));
});

app.put("/api/movies/:id", requireAdmin, (req, res) => {
  const existing = db.prepare("SELECT * FROM movies WHERE id = ?").get(req.params.id);
  if (!existing) return res.status(404).json({ error: "Film introuvable." });
  const m = req.body || {};
  const get = (f, fallback) => (f in m ? m[f] : fallback);
  db.prepare(`
    UPDATE movies SET title=?, original_title=?, year=?, director=?, actors=?, genre=?, status=?, rating=?, runtime=?, poster=?, notes=?, updated_at=?
    WHERE id=?
  `).run(
    String(get("title", existing.title)).trim() || existing.title,
    get("original_title", existing.original_title),
    get("year", existing.year) != null ? Number(get("year", existing.year)) : null,
    get("director", existing.director),
    get("actors", existing.actors),
    get("genre", existing.genre),
    get("status", existing.status) === "vu" ? "vu" : "à voir",
    get("rating", existing.rating) != null && get("rating", existing.rating) !== "" ? Number(get("rating", existing.rating)) : null,
    get("runtime", existing.runtime) != null ? Number(get("runtime", existing.runtime)) : null,
    get("poster", existing.poster),
    get("notes", existing.notes),
    now(), req.params.id
  );
  res.json(rowToMovie(db.prepare("SELECT * FROM movies WHERE id = ?").get(req.params.id)));
});

app.delete("/api/movies/:id", requireAdmin, (req, res) => {
  const r = db.prepare("DELETE FROM movies WHERE id = ?").run(req.params.id);
  if (r.changes === 0) return res.status(404).json({ error: "Film introuvable." });
  res.json({ ok: true });
});

app.delete("/api/movies", requireAdmin, (req, res) => {
  const r = db.prepare("DELETE FROM movies").run();
  res.json({ ok: true, deleted: r.changes });
});

/* Import XML (admin) — corps = XML brut */
app.post("/api/import/xml", requireAdmin, express.text({ type: () => true, limit: "30mb" }), (req, res) => {
  try {
    res.json(importFilmotechXml(String(req.body || "")));
  } catch (e) {
    res.status(400).json({ error: "Import impossible : " + e.message });
  }
});

/* TMDB (admin) — la clé ne quitte jamais le serveur */
app.post("/api/settings/tmdb-key", requireAdmin, (req, res) => {
  const key = String((req.body || {}).tmdbKey || "").trim();
  if (!key) return res.status(400).json({ error: "Clé vide." });
  setSetting("tmdb_key", key);
  res.json({ ok: true });
});

/* Recherche TMDB (admin) : { title, year } -> résultats de recherche ;
   { tmdbId } -> fiche détaillée */
app.post("/api/tmdb/lookup", requireAdmin, async (req, res) => {
  const key = tmdbKey();
  if (!key) return res.status(400).json({ error: "Clé API TMDB non configurée (serveur)." });
  const { title, year, tmdbId } = req.body || {};
  try {
    if (tmdbId) {
      const det = await tmdbGet("https://api.themoviedb.org/3/movie/" + tmdbId +
        "?api_key=" + encodeURIComponent(key) + "&language=fr-FR&append_to_response=credits");
      return res.json({ results: [{ id: tmdbId, release_date: det.release_date, title: det.title, vote_average: det.vote_average, details: det }] });
    }
    if (!title) return res.status(400).json({ error: "Titre requis." });
    let url = "https://api.themoviedb.org/3/search/movie?api_key=" + encodeURIComponent(key) +
      "&language=fr-FR&query=" + encodeURIComponent(String(title));
    if (year) url += "&year=" + encodeURIComponent(year);
    const search = await tmdbGet(url);
    const results = (search.results || []).slice(0, 8);
    if (results.length === 1) {
      const det = await tmdbGet("https://api.themoviedb.org/3/movie/" + results[0].id +
        "?api_key=" + encodeURIComponent(key) + "&language=fr-FR&append_to_response=credits");
      results[0].details = det;
    }
    res.json({ results });
  } catch (e) {
    res.status(e.status === 401 ? 502 : 500).json({ error: "TMDB : " + e.message });
  }
});

app.post("/api/tmdb/fill/:id", requireAdmin, async (req, res) => {
  try {
    const { movie, found } = await tmdbFillMovie(req.params.id);
    res.json({ found, movie });
  } catch (e) {
    const status = /non configurée/.test(e.message) ? 400 : (e.status === 404 ? 404 : e.status === 401 ? 502 : 500);
    res.status(status).json({ error: e.message });
  }
});

/* Fichiers statiques du front office */
app.use(express.static(PUBLIC_DIR));
app.get(/^\/(?!api\/).*/, (req, res) => res.sendFile(path.join(PUBLIC_DIR, "index.html")));

app.listen(PORT, () => {
  console.log(`🎬 Ma Cinémathèque en écoute sur http://localhost:${PORT}${BASE_PATH ? BASE_PATH + "/" : "/"}`);
  console.log(`   Admin : ${passwordAuth ? "configuré" : "NON configuré (mutations refusées)"} — TMDB : ${tmdbKey() ? "configuré" : "non configuré"}`);
});
