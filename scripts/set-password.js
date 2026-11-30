/* Génère data/auth.json à partir d'un mot de passe passé en argument.
   Usage : npm run set-password -- "monMotDePasse" */
"use strict";
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

const password = process.argv[2];
if (!password) {
  console.error('Usage : npm run set-password -- "motdepasse"');
  process.exit(1);
}
const dataDir = path.join(__dirname, "..", "data");
fs.mkdirSync(dataDir, { recursive: true });
const salt = crypto.randomBytes(16).toString("hex");
const hash = crypto.scryptSync(password, salt, 64).toString("hex");
fs.writeFileSync(path.join(dataDir, "auth.json"), JSON.stringify({ salt, hash }), { mode: 0o600 });
console.log("✅ Mot de passe admin enregistré (data/auth.json). Redémarrez le serveur si nécessaire.");
