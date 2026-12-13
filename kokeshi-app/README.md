# Kokeshi-shu — collection de kokeshi

Petite application web (Flask + SQLite) pour présenter et gérer une
collection de kokeshi, prévue pour tourner sur un **serveur local Lubuntu
derrière Caddy**.

## Pages

**Public :**
- Accueil (avec les dernières arrivées)
- Qu'est-ce que les kokeshi ?
- Histoire des kokeshi
- Artistes connus et styles (11 écoles traditionnelles + sosaku)
- Qui suis-je ?
- Ma collection : recherche, filtres par style/artiste, galerie photo,
  valeur approximative, fiche détaillée par kokeshi

**Back-office (`/admin`) :**
- Tableau de bord (compteurs, valeur totale de la collection)
- CRUD complet des kokeshi (artiste, style/école, origine, année, hauteur,
  bois, état, date d'acquisition, valeur estimée + devise, description)
- Galerie photo par kokeshi (multi-upload, photo principale, légendes,
  suppression)
- Édition des pages du site en Markdown (titre, libellé et ordre de menu,
  nouvelle page, page d'accueil)
- Paramètres du site (titre, sous-titre, pied de page)
- Changement de mot de passe

## Installation sur Lubuntu (derrière Caddy)

### 1. Dépendances

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip caddy
```

### 2. Déployer l'application

```bash
sudo mkdir -p /opt/kokeshi-app
sudo cp -r . /opt/kokeshi-app          # ou git clone …
cd /opt/kokeshi-app
sudo python3 -m venv venv
sudo ./venv/bin/pip install -r requirements.txt
sudo chown -R www-data:www-data /opt/kokeshi-app
```

Au premier démarrage, la base SQLite (`instance/kokeshi.db`), les pages de
contenu et le compte admin sont créés automatiquement.

- identifiant par défaut : `admin`
- mot de passe par défaut : `kokeshi-admin` → **à changer immédiatement**
  depuis `/admin` (bouton « Changer le mot de passe »).

### 3. Service systemd (démarrage automatique)

```bash
sudo cp kokeshi.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now kokeshi
systemctl status kokeshi
```

### 4. Caddy

```bash
sudo cp Caddyfile /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

Par défaut le `Caddyfile` répond sur `http://kokeshi.local` (mDNS Avahi est
préinstallé sur Lubuntu ; si le nom `.local` ne résout pas depuis votre
machine, utilisez l'IP du serveur ou décommentez le bloc `:80` du
`Caddyfile`).

- Site public : `http://kokeshi.local/`
- Back-office : `http://kokeshi.local/admin`

### 5. Tester en local (sans Caddy, pour développer)

```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
./venv/bin/python app.py        # http://127.0.0.1:8000
```

## Sauvegarde

Tout l'état de l'application tient dans deux dossiers :

- `instance/kokeshi.db` — la base (pages, collection, paramètres)
- `instance/uploads/` — les photos

Sauvegardez ces deux dossiers (ex. cron `rsync` vers un disque externe).

## Choix techniques

- **Flask + SQLite** : aucune base à installer, un seul process, parfait pour
  un serveur familial ; la base est un simple fichier.
- **Markdown** pour le contenu des pages : éditable depuis le back-office
  sans toucher au HTML.
- **Caddy** sert les fichiers statiques et les photos directement, et
  proxifie le reste vers gunicorn — HTTPS local possible plus tard en
  ajoutant un domaine réel.
- **Sécurité** : sessions signées, protection CSRF sur tous les formulaires,
  mots de passe hachés (PBKDF2), uploads filtrés par extension et renommés
  (UUID), limite de taille de requête 16 Mo.
