"""Kokeshi-shu (kokeshi collection) — petite application Flask + SQLite.

Front-office public : pages documentaires, collection avec galerie photo.
Back-office /admin : édition des pages et gestion complète de la collection.

Conçu pour tourner derrière Caddy (reverse proxy) sur un serveur local.
"""

import os
import re
import sqlite3
import uuid
from datetime import datetime
from functools import wraps

import markdown
from flask import (
    Flask, abort, flash, g, redirect, render_template, request, session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INSTANCE_DIR = os.path.join(BASE_DIR, "instance")
DB_PATH = os.environ.get("KOKESHI_DB", os.path.join(INSTANCE_DIR, "kokeshi.db"))
UPLOAD_FOLDER = os.environ.get(
    "KOKESHI_UPLOADS", os.path.join(INSTANCE_DIR, "uploads")
)
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp"}
MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16 Mo par requête

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_CONTENT_LENGTH
os.makedirs(INSTANCE_DIR, exist_ok=True)
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# Clé secrète : variable d'environnement, sinon fichier persistant instance/secret_key
_secret = os.environ.get("KOKESHI_SECRET_KEY")
if not _secret:
    _keyfile = os.path.join(INSTANCE_DIR, "secret_key")
    if os.path.exists(_keyfile):
        _secret = open(_keyfile, "r", encoding="utf-8").read().strip()
    else:
        _secret = uuid.uuid4().hex + uuid.uuid4().hex
        with open(_keyfile, "w", encoding="utf-8") as fh:
            fh.write(_secret)
        os.chmod(_keyfile, 0o600)
app.secret_key = _secret

# Déploiement en sous-chemin derrière Caddy (ex. BASE_PATH=/kokeshi).
# Le middleware pose SCRIPT_NAME : tous les url_for() génèrent des liens préfixés.
BASE_PATH = os.environ.get("BASE_PATH", "").strip().rstrip("/")


class _ScriptName:
    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        if BASE_PATH:
            environ["SCRIPT_NAME"] = BASE_PATH
            path = environ.get("PATH_INFO", "")
            if path == BASE_PATH:
                environ["PATH_INFO"] = "/"
            elif path.startswith(BASE_PATH + "/"):
                environ["PATH_INFO"] = path[len(BASE_PATH):]
        return self.wsgi_app(environ, start_response)


app.wsgi_app = _ScriptName(app.wsgi_app)


# ---------------------------------------------------------------------------
# Base de données
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS admin (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    username TEXT NOT NULL,
    password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    nav_label TEXT,
    nav_order INTEGER NOT NULL DEFAULT 0,
    in_nav INTEGER NOT NULL DEFAULT 1,
    is_home INTEGER NOT NULL DEFAULT 0,
    content TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kokeshi (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    artist TEXT,
    style TEXT,
    origin TEXT,
    year TEXT,
    height_cm REAL,
    material TEXT,
    condition TEXT,
    acquisition_date TEXT,
    estimated_value REAL,
    currency TEXT NOT NULL DEFAULT 'EUR',
    description TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS photos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kokeshi_id INTEGER NOT NULL REFERENCES kokeshi(id) ON DELETE CASCADE,
    filename TEXT NOT NULL UNIQUE,
    caption TEXT,
    is_main INTEGER NOT NULL DEFAULT 0,
    position INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_photos_kokeshi ON photos(kokeshi_id);
"""


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)

    now = datetime.now().isoformat(timespec="seconds")

    if db.execute("SELECT COUNT(*) FROM settings").fetchone()[0] == 0:
        db.executemany(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            [
                ("site_title", "Ma collection de kokeshi"),
                ("site_tagline", "Poupées traditionnelles du Japon"),
                ("footer_note", "Collection personnelle — kokeshi-shu"),
            ],
        )

    if db.execute("SELECT COUNT(*) FROM admin").fetchone()[0] == 0:
        default_password = os.environ.get("KOKESHI_ADMIN_PASSWORD", "kokeshi-admin")
        db.execute(
            "INSERT INTO admin (id, username, password_hash) VALUES (1, ?, ?)",
            (
                os.environ.get("KOKESHI_ADMIN_USERNAME", "admin"),
                generate_password_hash(default_password),
            ),
        )

    if db.execute("SELECT COUNT(*) FROM pages").fetchone()[0] == 0:
        db.executemany(
            "INSERT INTO pages (slug, title, nav_label, nav_order, in_nav, is_home,"
            " content, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "accueil", "Accueil", "Accueil", 0, 0, 1,
                    SEED_PAGES["accueil"], now,
                ),
                (
                    "quest-ce-que-les-kokeshi",
                    "Qu'est-ce que les kokeshi ?",
                    "Qu'est-ce que les kokeshi ?", 1, 1, 0,
                    SEED_PAGES["questce"], now,
                ),
                (
                    "histoire-des-kokeshi", "Histoire des kokeshi",
                    "Histoire", 2, 1, 0,
                    SEED_PAGES["histoire"], now,
                ),
                (
                    "artistes-et-styles", "Artistes connus et styles",
                    "Artistes & styles", 3, 1, 0,
                    SEED_PAGES["artistes"], now,
                ),
                (
                    "qui-suis-je", "Qui suis-je ?", "Qui suis-je ?", 4, 1, 0,
                    SEED_PAGES["quisuisje"], now,
                ),
            ],
        )

    db.commit()
    db.close()


# ---------------------------------------------------------------------------
# Contenu initial des pages (éditable ensuite depuis /admin)
# ---------------------------------------------------------------------------

SEED_PAGES = {}

SEED_PAGES["accueil"] = """Bienvenue dans ma collection de **kokeshi** !

Les kokeshi sont des poupées japonaises traditionnelles, façonnées à la main
dans du bois par des artisans appelés *kokeshi-shi*. Nées dans la région de
Tōhoku il y a environ deux siècles, elles sont aujourd'hui à la fois objets
de patrimoine, œuvres d'art contemporaines et objets de collection.

Utilisez le menu pour découvrir ce que sont les kokeshi, leur histoire,
les artistes et les styles qui les ont fait connaître — ou parcourez
**[ma collection](collection)**.
"""

SEED_PAGES["questce"] = """## Définition

Une **kokeshi** (こけし) est une poupée japonaise simple, composée d'un corps
en forme de cylindre et d'une tête ronde, taillées dans du bois à la main sur
un tour à bois (*rokuro*). Elle n'a ni bras ni jambes, mais est peinte à la
main : traits du visage, motifs floraux et anneaux de couleur sur le corps.
Une couche de cire finale donne au bois son éclat caractéristique.

## Poupées traditionnelles et créatives

On distingue deux grandes familles :

- **Les kokeshi traditionnelles (dento-kokeshi)** : liées aux onze ateliers
  historiques de la région de Tōhoku (nord du Japon). Chaque « école » ou
  *kei* a ses formes, ses couleurs et ses motifs propres.
- **Les kokeshi créatives (sosaku-kokeshi)**, apparues après la Seconde
  Guerre mondiale : l'artiste s'affranchit des canons traditionnels. Formes
  libres, silhouettes stylisées, expressions très personnelles — ce sont de
  véritables sculptures d'art, très recherchées des collectionneurs.

## Anatomie d'une kokeshi

- **Atama** : la tête, ronde ou cylindrique, souvent posée sur le corps de
  façon à tourner.
- **Do** : le corps, cylindrique, légèrement évasé.
- **Menso** : les traits du visage (yeux, nez, bouche), peints au pinceau.
- **Hana-moyō** : les motifs floraux peints sur le corps (marguerites,
  prunus, chrysanthèmes, anémones…).
- **Rokuro-moyō** : les anneaux concentriques laissés par le tour à bois.

## Tailles et fabrication

Les kokeshi mesurent généralement de 10 à 40 cm. Le bois le plus utilisé est
le *mizuki* (cornouiller), séché parfois plusieurs années avant d'être tourné ;
on emploie aussi le cerisier, le zelkova (*keyaki*) ou le poirier. Toutes les
étapes — tournage, ponçage, peinture, cire — sont réalisées par un seul
artisan.
"""

SEED_PAGES["histoire"] = """## Les origines (période Edo)

Les kokeshi apparaissent au **début du XIXe siècle** dans le nord du Japon,
la région de **Tōhoku**, au cœur des stations thermales (*onsen*) des
montagnes. Les *kiji-ya*, menuisiers-tourneurs itinérants qui fabriquaient
bols et plateaux en bois, se mirent à tailler de petites poupées pour les
vendre aux visiteurs des sources chaudes et aux fermiers.

Plusieurs hypothèses expliquent leur naissance :

- **objets-souvenirs** vendus aux curistes des onsen ;
- **jouets pour les enfants** des campagnes ;
- **porte-bonheur** lié au désir d'enfants, offertes lors des fêtes
  printanières, ou messagères censées porter les prières aux dieux.

## Une poupée mystérieuse

L'étymologie même du mot reste discutée : en 1939, lors de la première
exposition nationale de kokeshi à Naruko, le kanji こけし a été officiellement
retenus sans signification fixe, en laissant à chacun la liberté de
l'interpréter. Ce flou nourrit tout le charme de l'objet.

## De l'artisanat à l'art

- **1929** : première mention dans un dictionnaire encyclopédique ; les
  intellectuels japonais commencent à collectionner ces poupées paysannes.
- **Après 1945** : les soldats américains rapportent des kokeshi, ce qui
  lance la vogue internationale. Les artisans du Tōhoku délaissent les
  canons pour créer des formes libres : c'est la naissance des
  **sosaku-kokeshi**.
- **1954** : création du concours national des kokeshi créatives
  (*Zenkoku Sōsaku Kokeshi Ten*), toujours organisé aujourd'hui.
- **Aujourd'hui** : les deux traditions coexistent. Une dizaine de maîtres
  reçoivent le titre de *Dento Kōgeishi* (artisan du patrimoine) ; les
  kokeshi sont devenues l'un des souvenirs les plus emblématiques du Japon,
  et leurs créations contemporaines côtoient les galeries d'art.

## Les kokeshi dans la culture

La kokeshi inspire depuis longtemps les illustrateurs et les designers : elle
aurait inspiré les premières poupées LEGO, les figurines de Silvia Hidalgo ou
encore le personnage de « Little Miss No Name » de Hasbro. Des festivals lui
sont consacrés chaque année, notamment à **Naruko Onsen** (préfecture de
Miyagi) et à **Shiroishi** (préfecture de Miyagi, Kokeshi-jinja, le sanctuaire
des kokeshi).
"""

SEED_PAGES["artistes"] = """## Les écoles traditionnelles (dento-kei)

Il existe **onze écoles traditionnelles**, héritières des ateliers
d'origine du Tōhoku :

| École | Préfecture | Signes distinctifs |
|---|---|---|
| **Tsuchiyu** | Fukushima | Corps fin, tête rayée de fines lignes noires, motifs d'*asamakura* (anémones) |
| **Yajirō** | Miyagi | « Yeux en larmes » mornes, bonnet rayé rouge, corpstrapézoïdal |
| **Tōgatta** | Miyagi | Tête plate, marguerites rouges, bois de cerisier |
| **Naruko** | Miyagi | La plus répandue : tête large, yeux plissés, corps en cloche, craquements caractéristiques au tournage |
| **Nakanosawa** | Akita | Motif « **tâches d'œil de chat** » (janome), grandes marguerites, bois de mizuki jaune |
| **Hijiori** | Yamagata | Tête traversée de deux anneaux rouges et noirs |
| **Yamagata (Sakunami)** | Yamagata | Corps fin, motifs floraux denses |
| **Zaō** | Miyagi / Yamagata | École récente, corps au galbe marqué |
| **Kijiyama** | Akita | Silhouette trapue, motifs simples, bois de cerisier \
  à grain apparent, pas de tour entre tête et corps |
| **Nambu** | Iwate / Aomori | Petites têtes rondes, lignes fines |
| **Tsugaru** | Aomori | Tête double anneau, corps élancé |

## Les artistes créatifs (sosaku-kei)

Les kokeshi créatives sont signées par des artistes individuels. Quelques
noms incontournables :

- **Yamauchi Tōkichi (山内徳吉, 1911–2000)** : maître de l'école Hijiori devenu
  l'un des pères des kokeshi créatives ; Trésor national vivant du Japon en
  1979. Ses silhouettes épurées aux courbes féminines sont parmi les plus
  recherchées.
- **Satō Haruji (佐藤春晴, 1903–1982)** : créateur des « kokeshi danseuses »,
  au buste incliné et aux têtes délicates.
- **Sekiguchi Tōa (関口富男, 1919–1997)** : son « Ohigen-sama », sœur jumelle
  du style Yajirō, est une icône du genre.
- **Ishihara Hideo (石原秀男, 1932–2008)** : silhouettes très stylisées à la
  tête tournée vers le ciel.
- **Usaburō (宇三次, 1935–2015)** : ses kokeshi aux visages d'enfants
  souriants, fabriquées en série dans son atelier de Shiroishi, ont popularisé
  la kokeshi moderne dans tout le Japon.
- **Kano Seishirō, Kishi Masayoshi, Watanabe Masanobu** : autres figures
  majeures du concours national.

## Comment reconnaître un style ?

La tête (forme, rayures du bonnet), les yeux (dits « en larmes » ou
« plissés »), les motifs floraux et la forme du corps permettent en général
d'identifier l'école d'origine. Pour les créatives, **la signature gravée au
dos** (kanji de l'artiste ou de l'atelier) est déterminante : vérifiez
toujours la base et le dos de la tête à la loupe.
"""

SEED_PAGES["quisuisje"] = """## Collectionneur(euse) de kokeshi

*Cette page est à personnaliser depuis le back-office.*

Quelques idées de contenu : comment et quand la collection a commencé,
les régions et artistes préférés, les critères de choix (signature, état du
bois, école), les expositions ou marchés visités (Naruko, Tokyo, brocantes
françaises)…

> Modifiez ce texte dans **Admin → Pages → Qui suis-je ?**
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def markdown_text(text):
    return markdown.markdown(
        text or "",
        extensions=["extra", "tables", "sane_lists"],
        output_format="html5",
    )


def setting(key, default=""):
    row = get_db().execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


@app.context_processor
def inject_globals():
    if not has_db():
        return {}
    return {
        "site_title": setting("site_title", "Ma collection de kokeshi"),
        "site_tagline": setting("site_tagline", ""),
        "footer_note": setting("footer_note", ""),
        "nav_pages": get_db().execute(
            "SELECT slug, title, nav_label FROM pages WHERE in_nav = 1 AND is_home = 0"
            " ORDER BY nav_order, id"
        ).fetchall(),
        "csrf_token": session.get("csrf_token", ""),
    }


def has_db():
    try:
        get_db().execute("SELECT 1 FROM settings LIMIT 1")
        return True
    except sqlite3.Error:
        return False


@app.template_filter("md")
def md_filter(text):
    return markdown_text(text)


@app.template_filter("eur")
def eur_filter(value, currency="EUR"):
    if value is None or value == "":
        return None
    symbols = {"EUR": "€", "USD": "$", "JPY": "¥", "GBP": "£"}
    suffix = symbols.get(currency, currency)
    return f"{float(value):,.0f} {suffix}".replace(",", " ")


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def save_photo(file_storage):
    if not file_storage or not file_storage.filename or not allowed_file(file_storage.filename):
        return None
    ext = file_storage.filename.rsplit(".", 1)[1].lower()
    filename = f"{uuid.uuid4().hex}.{ext}"
    file_storage.save(os.path.join(UPLOAD_FOLDER, filename))
    return filename


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    return send_from_directory_upload(filename)


def send_from_directory_upload(filename):
    from flask import send_from_directory
    return send_from_directory(UPLOAD_FOLDER, filename)


# ---------------------------------------------------------------------------
# Sécurité admin
# ---------------------------------------------------------------------------

@app.before_request
def csrf_protect():
    if request.method == "POST":
        token = session.get("csrf_token")
        form_token = request.form.get("csrf_token")
        if not token or token != form_token:
            abort(400, "Jeton CSRF invalide — rechargez la page et réessayez.")


def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not session.get("admin_logged"):
            return redirect(url_for("admin_login", next=request.path))
        return f(*args, **kwargs)
    return wrapper


# ---------------------------------------------------------------------------
# Front-office
# ---------------------------------------------------------------------------

@app.route("/")
def home():
    page = get_db().execute("SELECT * FROM pages WHERE is_home = 1 LIMIT 1").fetchone()
    if page is None:
        page = get_db().execute("SELECT * FROM pages ORDER BY nav_order LIMIT 1").fetchone()
    kokeshi_count = get_db().execute("SELECT COUNT(*) FROM kokeshi").fetchone()[0]
    latest = get_db().execute(
        "SELECT k.*, (SELECT filename FROM photos p WHERE p.kokeshi_id = k.id"
        " ORDER BY p.is_main DESC, p.position, p.id LIMIT 1) AS main_photo"
        " FROM kokeshi k ORDER BY k.created_at DESC, k.id DESC LIMIT 3"
    ).fetchall()
    return render_template("page.html", page=page, latest=latest, kokeshi_count=kokeshi_count)


@app.route("/page/<slug>")
def page(slug):
    row = get_db().execute("SELECT * FROM pages WHERE slug = ?", (slug,)).fetchone()
    if row is None:
        abort(404)
    return render_template("page.html", page=row)


@app.route("/collection")
def collection():
    q = request.args.get("q", "").strip()
    style = request.args.get("style", "").strip()
    artist = request.args.get("artist", "").strip()

    sql = ("SELECT k.*, (SELECT filename FROM photos p WHERE p.kokeshi_id = k.id"
           " ORDER BY p.is_main DESC, p.position, p.id LIMIT 1) AS main_photo FROM kokeshi k WHERE 1=1")
    params = []
    if q:
        sql += " AND (k.name LIKE ? OR k.description LIKE ? OR k.artist LIKE ?)"
        like = f"%{q}%"
        params += [like, like, like]
    if style:
        sql += " AND k.style = ?"
        params.append(style)
    if artist:
        sql += " AND k.artist = ?"
        params.append(artist)
    sql += " ORDER BY k.created_at DESC, k.id DESC"

    items = get_db().execute(sql, params).fetchall()
    styles = [r[0] for r in get_db().execute(
        "SELECT DISTINCT style FROM kokeshi WHERE style IS NOT NULL AND style != '' ORDER BY style")]
    artists = [r[0] for r in get_db().execute(
        "SELECT DISTINCT artist FROM kokeshi WHERE artist IS NOT NULL AND artist != '' ORDER BY artist")]

    total_value = get_db().execute(
        "SELECT SUM(estimated_value) FROM kokeshi").fetchone()[0]

    return render_template(
        "collection.html", items=items, styles=styles, artists=artists,
        q=q, style=style, artist=artist, total_value=total_value,
    )


@app.route("/kokeshi/<int:item_id>")
def kokeshi_detail(item_id):
    item = get_db().execute("SELECT * FROM kokeshi WHERE id = ?", (item_id,)).fetchone()
    if item is None:
        abort(404)
    photos = get_db().execute(
        "SELECT * FROM photos WHERE kokeshi_id = ? ORDER BY is_main DESC, position, id",
        (item_id,),
    ).fetchall()
    return render_template("kokeshi_detail.html", item=item, photos=photos)


# ---------------------------------------------------------------------------
# Admin — authentification et dashboard
# ---------------------------------------------------------------------------

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    session["csrf_token"] = session.get("csrf_token") or uuid.uuid4().hex
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        row = get_db().execute("SELECT * FROM admin WHERE id = 1").fetchone()
        if row and row["username"] == username and check_password_hash(row["password_hash"], password):
            session["admin_logged"] = True
            session["csrf_token"] = uuid.uuid4().hex
            dest = request.args.get("next") or ""
            if dest.startswith("/"):
                return redirect(request.script_root + dest)
            return redirect(url_for("admin_dashboard"))
        flash("Identifiant ou mot de passe incorrect.", "error")
    return render_template("admin/login.html")


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    session.pop("admin_logged", None)
    flash("Vous êtes déconnecté(e).", "ok")
    return redirect(url_for("home"))


@app.route("/admin")
@login_required
def admin_dashboard():
    db = get_db()
    counts = {
        "pages": db.execute("SELECT COUNT(*) FROM pages").fetchone()[0],
        "kokeshi": db.execute("SELECT COUNT(*) FROM kokeshi").fetchone()[0],
        "photos": db.execute("SELECT COUNT(*) FROM photos").fetchone()[0],
    }
    total_value = db.execute("SELECT SUM(estimated_value) FROM kokeshi").fetchone()[0]
    return render_template("admin/dashboard.html", counts=counts, total_value=total_value)


@app.route("/admin/password", methods=["GET", "POST"])
@login_required
def admin_password():
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        row = get_db().execute("SELECT * FROM admin WHERE id = 1").fetchone()
        if not row or not check_password_hash(row["password_hash"], current):
            flash("Mot de passe actuel incorrect.", "error")
        elif len(new) < 8:
            flash("Le nouveau mot de passe doit faire au moins 8 caractères.", "error")
        elif new != confirm:
            flash("La confirmation ne correspond pas.", "error")
        else:
            get_db().execute(
                "UPDATE admin SET password_hash = ? WHERE id = 1",
                (generate_password_hash(new),),
            )
            get_db().commit()
            flash("Mot de passe mis à jour.", "ok")
            return redirect(url_for("admin_dashboard"))
    return render_template("admin/password.html")


# ---------------------------------------------------------------------------
# Admin — pages
# ---------------------------------------------------------------------------

@app.route("/admin/pages")
@login_required
def admin_pages():
    pages = get_db().execute("SELECT * FROM pages ORDER BY nav_order, id").fetchall()
    return render_template("admin/pages.html", pages=pages)


@app.route("/admin/pages/new", methods=["GET", "POST"])
@login_required
def admin_page_new():
    if request.method == "POST":
        slug = re.sub(r"[^a-z0-9-]+", "-", request.form.get("slug", "").strip().lower()).strip("-")
        title = request.form.get("title", "").strip()
        if not slug or not title:
            flash("Titre et identifiant (slug) obligatoires.", "error")
        elif get_db().execute("SELECT 1 FROM pages WHERE slug = ?", (slug,)).fetchone():
            flash("Cet identifiant existe déjà.", "error")
        else:
            get_db().execute(
                "INSERT INTO pages (slug, title, nav_label, nav_order, in_nav, is_home,"
                " content, updated_at) VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    slug, title,
                    request.form.get("nav_label", "").strip() or title,
                    int(request.form.get("nav_order") or 99),
                    1 if request.form.get("in_nav") else 0,
                    request.form.get("content", ""),
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
            get_db().commit()
            flash("Page créée.", "ok")
            return redirect(url_for("admin_page_edit", slug=slug))
    return render_template("admin/page_form.html", page=None)


@app.route("/admin/pages/<slug>", methods=["GET", "POST"])
@login_required
def admin_page_edit(slug):
    page = get_db().execute("SELECT * FROM pages WHERE slug = ?", (slug,)).fetchone()
    if page is None:
        abort(404)
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        if not title:
            flash("Le titre est obligatoire.", "error")
        else:
            get_db().execute(
                "UPDATE pages SET title = ?, nav_label = ?, nav_order = ?, in_nav = ?,"
                " is_home = ?, content = ?, updated_at = ? WHERE slug = ?",
                (
                    title,
                    request.form.get("nav_label", "").strip() or title,
                    int(request.form.get("nav_order") or 0),
                    1 if request.form.get("in_nav") else 0,
                    1 if request.form.get("is_home") else 0,
                    request.form.get("content", ""),
                    datetime.now().isoformat(timespec="seconds"),
                    slug,
                ),
            )
            if request.form.get("is_home"):
                get_db().execute("UPDATE pages SET is_home = 0 WHERE slug != ?", (slug,))
            get_db().commit()
            flash("Page enregistrée.", "ok")
            return redirect(url_for("admin_page_edit", slug=slug))
    return render_template("admin/page_form.html", page=page)


@app.route("/admin/pages/<slug>/delete", methods=["POST"])
@login_required
def admin_page_delete(slug):
    page = get_db().execute("SELECT * FROM pages WHERE slug = ?", (slug,)).fetchone()
    if page and page["is_home"]:
        flash("Impossible de supprimer la page d'accueil.", "error")
    else:
        get_db().execute("DELETE FROM pages WHERE slug = ?", (slug,))
        get_db().commit()
        flash("Page supprimée.", "ok")
    return redirect(url_for("admin_pages"))


@app.route("/admin/settings", methods=["GET", "POST"])
@login_required
def admin_settings():
    keys = ("site_title", "site_tagline", "footer_note")
    if request.method == "POST":
        for key in keys:
            get_db().execute(
                "INSERT INTO settings (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, request.form.get(key, "").strip()),
            )
        get_db().commit()
        flash("Paramètres enregistrés.", "ok")
        return redirect(url_for("admin_settings"))
    return render_template("admin/settings.html", settings={k: setting(k) for k in keys})


# ---------------------------------------------------------------------------
# Admin — kokeshi
# ---------------------------------------------------------------------------

@app.route("/admin/kokeshi")
@login_required
def admin_kokeshi():
    items = get_db().execute(
        "SELECT k.*, (SELECT filename FROM photos p WHERE p.kokeshi_id = k.id"
        " ORDER BY p.is_main DESC, p.position, p.id LIMIT 1) AS main_photo,"
        " (SELECT COUNT(*) FROM photos p WHERE p.kokeshi_id = k.id) AS photo_count"
        " FROM kokeshi k ORDER BY k.created_at DESC, k.id DESC"
    ).fetchall()
    return render_template("admin/kokeshi.html", items=items)


@app.route("/admin/kokeshi/new", methods=["GET", "POST"])
@login_required
def admin_kokeshi_new():
    return _kokeshi_form(None)


@app.route("/admin/kokeshi/<int:item_id>", methods=["GET", "POST"])
@login_required
def admin_kokeshi_edit(item_id):
    return _kokeshi_form(item_id)


def _kokeshi_form(item_id):
    db = get_db()
    item = db.execute("SELECT * FROM kokeshi WHERE id = ?", (item_id,)).fetchone() if item_id else None
    photos = (
        db.execute(
            "SELECT * FROM photos WHERE kokeshi_id = ? ORDER BY is_main DESC, position, id",
            (item_id,),
        ).fetchall()
        if item_id else []
    )
    if request.method == "POST":
        now = datetime.now().isoformat(timespec="seconds")
        values = _kokeshi_values_from_form()
        if not values[0]:
            flash("Le nom est obligatoire.", "error")
            return render_template("admin/kokeshi_form.html", item=item, photos=photos)
        if item is None:
            cur = db.execute(
                "INSERT INTO kokeshi (name, artist, style, origin, year, height_cm,"
                " material, condition, acquisition_date, estimated_value, currency,"
                " description, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                values + (now, now),
            )
            item_id = cur.lastrowid
            flash("Kokeshi ajoutée à la collection.", "ok")
        else:
            db.execute(
                "UPDATE kokeshi SET name = ?, artist = ?, style = ?, origin = ?,"
                " year = ?, height_cm = ?, material = ?, condition = ?,"
                " acquisition_date = ?, estimated_value = ?, currency = ?,"
                " description = ?, updated_at = ? WHERE id = ?",
                values + (now, item_id),
            )
            flash("Kokeshi enregistrée.", "ok")

        new_files = request.files.getlist("photos")
        added = 0
        for f in new_files:
            filename = save_photo(f)
            if filename:
                db.execute(
                    "INSERT INTO photos (kokeshi_id, filename, caption, is_main, position)"
                    " VALUES (?, ?, ?, 0, 99)",
                    (item_id, filename, request.form.get("new_photo_caption", "")),
                )
                added += 1
        if added:
            has_main = db.execute(
                "SELECT 1 FROM photos WHERE kokeshi_id = ? AND is_main = 1", (item_id,)
            ).fetchone()
            if not has_main:
                db.execute(
                    "UPDATE photos SET is_main = 1 WHERE id = (SELECT id FROM photos"
                    " WHERE kokeshi_id = ? ORDER BY position, id LIMIT 1)",
                    (item_id,),
                )
            flash(f"{added} photo(s) ajoutée(s).", "ok")

        db.commit()
        return redirect(url_for("admin_kokeshi_edit", item_id=item_id))
    return render_template("admin/kokeshi_form.html", item=item, photos=photos)


def _kokeshi_values_from_form():
    def num(field):
        raw = (request.form.get(field) or "").strip().replace(",", ".")
        return float(raw) if raw else None

    def text(field):
        return (request.form.get(field) or "").strip() or None

    return (
        (request.form.get("name") or "").strip(),
        text("artist"),
        text("style"),
        text("origin"),
        text("year"),
        num("height_cm"),
        text("material"),
        text("condition"),
        text("acquisition_date"),
        num("estimated_value"),
        (request.form.get("currency") or "EUR").strip(),
        (request.form.get("description") or "").strip(),
    )


@app.route("/admin/kokeshi/<int:item_id>/delete", methods=["POST"])
@login_required
def admin_kokeshi_delete(item_id):
    db = get_db()
    for photo in db.execute("SELECT filename FROM photos WHERE kokeshi_id = ?", (item_id,)):
        path = os.path.join(UPLOAD_FOLDER, photo["filename"])
        if os.path.exists(path):
            os.remove(path)
    db.execute("DELETE FROM photos WHERE kokeshi_id = ?", (item_id,))
    db.execute("DELETE FROM kokeshi WHERE id = ?", (item_id,))
    db.commit()
    flash("Kokeshi supprimée de la collection.", "ok")
    return redirect(url_for("admin_kokeshi"))


@app.route("/admin/photos/<int:photo_id>/delete", methods=["POST"])
@login_required
def admin_photo_delete(photo_id):
    db = get_db()
    photo = db.execute("SELECT * FROM photos WHERE id = ?", (photo_id,)).fetchone()
    if photo:
        path = os.path.join(UPLOAD_FOLDER, photo["filename"])
        if os.path.exists(path):
            os.remove(path)
        db.execute("DELETE FROM photos WHERE id = ?", (photo_id,))
        remaining = db.execute(
            "SELECT id FROM photos WHERE kokeshi_id = ? ORDER BY position, id LIMIT 1",
            (photo["kokeshi_id"],),
        ).fetchone()
        if remaining:
            db.execute("UPDATE photos SET is_main = 1 WHERE id = ?", (remaining["id"],))
        db.commit()
        flash("Photo supprimée.", "ok")
    return redirect(url_for("admin_kokeshi_edit", item_id=photo["kokeshi_id"]) if photo
                    else url_for("admin_kokeshi"))


@app.route("/admin/photos/<int:photo_id>/main", methods=["POST"])
@login_required
def admin_photo_main(photo_id):
    db = get_db()
    photo = db.execute("SELECT * FROM photos WHERE id = ?", (photo_id,)).fetchone()
    if photo:
        db.execute("UPDATE photos SET is_main = 0 WHERE kokeshi_id = ?", (photo["kokeshi_id"],))
        db.execute("UPDATE photos SET is_main = 1 WHERE id = ?", (photo_id,))
        db.commit()
        flash("Photo principale mise à jour.", "ok")
    return redirect(url_for("admin_kokeshi_edit", item_id=photo["kokeshi_id"]) if photo
                    else url_for("admin_kokeshi"))


@app.route("/admin/photos/<int:photo_id>/caption", methods=["POST"])
@login_required
def admin_photo_caption(photo_id):
    db = get_db()
    photo = db.execute("SELECT * FROM photos WHERE id = ?", (photo_id,)).fetchone()
    if photo:
        db.execute("UPDATE photos SET caption = ? WHERE id = ?",
                   (request.form.get("caption", "").strip(), photo_id))
        db.commit()
        flash("Légende enregistrée.", "ok")
    return redirect(url_for("admin_kokeshi_edit", item_id=photo["kokeshi_id"]) if photo
                    else url_for("admin_kokeshi"))


# ---------------------------------------------------------------------------
# Erreurs
# ---------------------------------------------------------------------------

@app.errorhandler(404)
def not_found(exc):
    return render_template("404.html"), 404


init_db()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, debug=False)
