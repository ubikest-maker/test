# 🎬 Ma Cinémathèque

Gestion d'une collection de films : **front office public en lecture** + **back office administré** (serveur Node.js, base SQLite, authentification).

> Ce dépôt contient aussi **[kokeshi-app/](kokeshi-app/)** : une application indépendante (Flask + SQLite) de gestion d'une collection de kokeshi, avec son propre back-office et sa config Caddy — voir [kokeshi-app/README.md](kokeshi-app/README.md).

## Deux modes de fonctionnement

| | Mode statique (local) | Mode serveur (back office) |
|---|---|---|
| Stockage | `localStorage` du navigateur | SQLite (`data/cinema.db`) sur le serveur |
| Consultation | Ce navigateur uniquement | Tout le monde (site web / webapp mobile) |
| Ajout / édition / suppression / import / TMDB | Libre | **Réservés à l'admin** (mot de passe) |

L'interface détecte automatiquement le mode : servie par le serveur → mode API ; ouverte en fichier local → mode localStorage.

## Mode serveur (recommandé)

Prérequis : Node.js ≥ 22.5.

```bash
npm install
npm run set-password -- "VotreMotDePasse"   # ou : ADMIN_PASSWORD=... 
npm start                                    # écoute sur :3000
```

Variables d'environnement :
- `ADMIN_PASSWORD` — mot de passe admin (alternative : `npm run set-password`)
- `PORT` — port d'écoute (défaut 3000)
- `TMDB_API_KEY` — clé TMDB côté serveur (sinon saisissable dans l'interface par l'admin)
- `BASE_PATH` — sous-chemin de déploiement derrière un reverse proxy (ex. `BASE_PATH=/cinema` avec Caddy)

Fonctionnement :
- **Visiteurs** : consultation, recherche, filtres, pagination, fiche détaillée — aucune écriture possible (API → 401)
- **Admin** : bouton « Admin » en en-tête → mot de passe → toutes les fonctions (ajout, modification, suppression, import XML, mise à jour TMDB). La clé TMDB est stockée sur le serveur et ne transite jamais dans le navigateur des visiteurs.
- Session de 12 h (cookie HttpOnly), limitation des tentatives de connexion (5 / 15 min / IP), mot de passe hashé (scrypt)

### Docker

```bash
docker build -t cinematheque .
docker run -d -p 3000:3000 -e ADMIN_PASSWORD="VotreMotDePasse" -v cinematheque-data:/app/data cinematheque
```

### Hébergement

Tout hôte Node.js convient : NAS (Synology/QNAP via Container Manager), Raspberry Pi, VPS, ou plateformes (Fly.io, Railway, Render…). Le dossier `data/` contient la base — à monter en volume persistant.

### Derrière Caddy (reverse proxy)

**Option 1 — sous-dossier** (s'intègre à une page d'accueil de projets) — fichier `Caddyfile` :

```
:80 {
    redir /cinema /cinema/ 301
    handle /cinema/* {
        reverse_proxy localhost:3000
    }
    # ... vos autres projets ici
}
```

et lancer l'app avec `BASE_PATH=/cinema` (ex. dans le service systemd : `Environment=BASE_PATH=/cinema`). L'app est alors servie sur `http://votre-pc/cinema/`.

**Option 2 — sous-domaine** (aucune variable d'env nécessaire) :

```
cinema.exemple.com {
    reverse_proxy localhost:3000
}
```

### Webapp mobile

Le site embarque un manifeste PWA : « Ajouter à l'écran d'accueil » depuis le navigateur mobile → lancement en plein écran comme une application.

## Mode statique (sans serveur)

Ouvrir `public/index.html` dans un navigateur, ou :

```bash
cd public
python3 -m http.server 8080
```

Tout fonctionne avec les données stockées dans le navigateur.

## Fonctionnalités (les deux modes)

- Fiches films : titre, année, réalisateur, acteurs, genre, statut (vu / à voir), note, durée, affiche, synopsis
- **Import XML Filmotech** (`<Filmotech_Films><Film>…`), tolérant aux caractères invalides, dédoublonné par `ID`
- **Récupération TMDB** (clé gratuite) : fiche unitaire (🔎) ou **mise à jour en masse** des films cochés
- Recherche, filtres genre/statut, tris, pagination 50/page, sélection multiple, fiche détaillée au clic
- Statistiques (nombre de films, vus, note moyenne)

## API (mode serveur)

| Méthode | Route | Accès |
|---|---|---|
| GET | `/api/movies` | public |
| GET | `/api/movies/:id` | public |
| POST | `/api/login` · `/api/logout` | public |
| GET | `/api/health` · `/api/me` | public |
| POST / PUT / DELETE | `/api/movies…` | admin |
| POST | `/api/import/xml` | admin |
| POST | `/api/tmdb/lookup` · `/api/tmdb/fill/:id` · `/api/settings/tmdb-key` | admin |
