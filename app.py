# -*- coding: utf-8 -*-
"""
MAKINTI — Maintenance Autonome
Flask + SQLite. Configuration par variables d'environnement (voir README.md et .env.example).
Local : python app.py   ·   Production : gunicorn app:app
"""
import os
import json
import math
import secrets
import re
import random
import sqlite3
import datetime as dt
from functools import wraps

from flask import (Flask, render_template, request, redirect, url_for, flash,
                   session, abort, g, jsonify, send_from_directory, send_file)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from werkzeug.middleware.proxy_fix import ProxyFix
from markupsafe import Markup, escape

import sap_integration as sap
from organes_data import ORGANES, CBGS_PLANT, RGB2_LINE, RGB2_EQUIPMENT, PET2_LINE, PET2_EQUIPMENT, UTL_LINE, UTL_EQUIPMENT, ABCO_PLANT, WATR_LINE, WATR_EQUIPMENT, WP1_LINE, WP1_EQUIPMENT
import pg_store
import i18n
from flask import render_template as _flask_render_template
from flask.templating import _render as _flask_render


def _load_dotenv(path):
    """Charge un fichier .env local s'il existe (les variables déjà définies sont prioritaires)."""
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.split(" #")[0].strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


_load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.abspath(os.environ.get("DATA_DIR", BASE))      # sur Render : le disque persistant
DB = os.path.join(DATA_DIR, "assetpilot.db")
UPLOADS = os.path.join(DATA_DIR, "uploads")
SCHEMA_VERSION = "6.3"
MIGRATABLE_VERSIONS = ("6.0", "6.1", "6.2")  # mises à jour sans perte de données

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)   # derrière le proxy HTTPS de Render
_secret = os.environ.get("SECRET_KEY")
if not _secret:
    import secrets as _secrets
    _secret = _secrets.token_hex(32)
    print("ATTENTION : SECRET_KEY non définie — clé temporaire (les sessions seront perdues au redémarrage).")
app.secret_key = _secret
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = os.environ.get("SESSION_COOKIE_SECURE", "0") == "1"
app.config["PERMANENT_SESSION_LIFETIME"] = dt.timedelta(hours=12)

# Compte administrateur créé au premier démarrage (base vide) — jamais de mot de passe dans le code
ADMIN_USER = os.environ.get("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
ADMIN_NAME = os.environ.get("ADMIN_NAME", "Administrateur")
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "")

# ---------------------------------------------------------------------------
# Référentiels
# ---------------------------------------------------------------------------
ROLES = [
    "Administrateur", "Opérateur", "Technicien",
    "Chef d'équipe Production", "Chef d'équipe Maintenance", "Leader SGA",
    "Plant Manager", "Groupe OE",
    "Responsable magasin", "Responsable maintenance", "Responsable méthode et fiabilité", "Expert ligne",
]
FIELD_ROLES = ("Opérateur", "Technicien")
TEAM_ROLES = ("Chef d'équipe Production", "Chef d'équipe Maintenance", "Leader SGA")
CHEF_ROLES = ("Chef d'équipe Production", "Chef d'équipe Maintenance")
CHEF_OF = {"Opérateur": "Chef d'équipe Production", "Technicien": "Chef d'équipe Maintenance"}
PLANT_ROLES = ("Plant Manager", "Responsable magasin", "Responsable maintenance", "Responsable méthode et fiabilité", "Expert ligne")
GLOBAL_ROLES = ("Administrateur", "Groupe OE")

TAG_TYPES = [
    {"key": "AM", "label": "AM", "color_name": "Bleu", "color": "#1687e8", "head": "#0d1f4f", "text": "#fff",
     "hint": "Anomalie traitable par l'opérateur"},
    {"key": "RCM", "label": "RCM", "color_name": "Rouge", "color": "#d71920", "head": "#d71920", "text": "#fff",
     "hint": "Nécessite l'intervention de la maintenance"},
    {"key": "SAFETY", "label": "Safety", "color_name": "Jaune", "color": "#f4c400", "head": "#f4c400", "text": "#1d1d1d",
     "hint": "Risque sécurité / HSE"},
]
TAG_TYPE = {t["key"]: t for t in TAG_TYPES}

STATUSES = ["Nouveau", "En cours", "Traité", "Contre-mesure"]
STATUS_INFO = {
    "Nouveau": {"color": "#d71920", "text": "#fff", "board": "Anomalies découvertes"},
    "En cours": {"color": "#f08a00", "text": "#fff", "board": "Anomalies en cours de traitement"},
    "Traité": {"color": "#58c48a", "text": "#0b3d22", "board": "Anomalies traitées"},
    "Contre-mesure": {"color": "#0b5e34", "text": "#fff", "board": "Contre-mesure (action préventive)"},
}

ANOMALY_TYPES = [
    "Défauts mineurs",
    "Absence des conditions de base",
    "Zones difficiles d'accès (HTR – Hard to Reach)",
    "Sources de contamination",
    "Défauts qualité",
    "Équipements / éléments inutiles",
    "Conditions dangereuses / situations à risque",
]
SOC_HTR_TYPES = ("Sources de contamination", "Zones difficiles d'accès (HTR – Hard to Reach)")
# type d'étiquette imposé par le type d'anomalie : condition dangereuse → Safety (jaune), HTR → RCM (rouge)
ANOMALY_FORCED_TYPE = {"Conditions dangereuses / situations à risque": "SAFETY",
                       "Zones difficiles d'accès (HTR – Hard to Reach)": "RCM"}
ANOMALY_EXAMPLES = {
    "Défauts mineurs": ["Saleté, poussière ou huile sur la machine", "Vis, boulon ou écrou desserré ou manquant",
                        "Usure, rayure ou légère déformation d'une pièce", "Bruit, vibration ou échauffement anormal",
                        "Petite fuite d'air, d'huile ou d'eau"],
    "Absence des conditions de base": ["Manque de lubrification (graisseur vide, niveau d'huile bas)", "Pas de repère de niveau ou de réglage",
                                       "Capot ou protection mal fixé", "Nettoyage régulier non fait", "Plaque d'identification illisible"],
    "Zones difficiles d'accès (HTR – Hard to Reach)": ["Zone difficile à nettoyer (sous un convoyeur, derrière un carter)",
                                                       "Point de graissage inaccessible sans démontage",
                                                       "Voyant ou manomètre impossible à lire", "Inspection qui demande un long arrêt ou un échafaudage"],
    "Sources de contamination": ["Fuite d'huile ou de graisse", "Projection de produit, d'eau ou de verre",
                                 "Poussière, débris de bouteilles ou d'étiquettes", "Fuite d'air comprimé ou de vapeur"],
    "Défauts qualité": ["Pièce de réglage usée qui provoque des rebuts", "Capteur ou détecteur défaillant",
                        "Mauvais réglage de format, niveau de remplissage instable", "Défaut de bouchage ou d'étiquetage dû à la machine"],
    "Équipements / éléments inutiles": ["Pièces, outils ou câbles inutilisés laissés sur la machine", "Supports, tuyaux ou fixations abandonnés",
                                        "Documents périmés, emballages ou chiffons laissés sur place"],
    "Conditions dangereuses / situations à risque": ["Protection ou carter manquant ou ouvert", "Arrêt d'urgence défaillant ou inaccessible",
                                                     "Câble électrique dénudé, armoire électrique ouverte", "Sol glissant, fuite sur un passage",
                                                     "Pièce en mouvement ou point chaud accessible"],
}


def forced_form(form):
    """Copie modifiable du formulaire, avec le type d'étiquette imposé par le type d'anomalie."""
    form = form.copy()
    forced = ANOMALY_FORCED_TYPE.get(form.get("anomaly_type"))
    if forced:
        form["type"] = forced
    return form

FREQUENCIES = ["Quotidienne", "Hebdomadaire", "Mensuelle", "Trimestrielle", "Semestrielle", "Annuelle"]
FREQ_STEP = {"Quotidienne": ("days", 1), "Hebdomadaire": ("days", 7), "Mensuelle": ("months", 1),
             "Trimestrielle": ("months", 3), "Semestrielle": ("months", 6), "Annuelle": ("months", 12)}
PLAN_PERIODS = {"semaine": ("Semaine", ["Quotidienne", "Hebdomadaire"]),
                "mois": ("Mois", ["Mensuelle", "Trimestrielle"]),
                "annee": ("Année", ["Semestrielle", "Annuelle"])}
CIL_TYPES = [("C", "Cleaning", "Nettoyage", "#1687e8"), ("I", "Inspection", "Inspection", "#f08a00"),
             ("L", "Lubrification", "Lubrification", "#17a45a"), ("S", "Serrage", "Serrage (Tightening)", "#6b4fd8")]
CIL = {c[0]: {"key": c[0], "label": c[1], "fr": c[2], "color": c[3]} for c in CIL_TYPES}
MACHINE_STATES = ["Machine à l'arrêt", "Machine en marche"]
DOC_TYPES = [("SOP", "SOP"), ("OPL", "OPL"), ("CHECK", "Checklist"), ("TECH", "Fiche technique")]
TASK_OPEN = ("À réaliser", "En cours")
TASK_DONE = ("Réalisée", "Confirmée")

PERMS = [
    ("tags_create", "Lancer un TAG"),
    ("tags_move", "Changer le statut des TAGs de son périmètre"),
    ("tags_all", "Agir sur tous les TAGs"),
    ("tags_edit_plant", "Modifier tous les TAGs de ses usines (sans les supprimer)"),
    ("tag_validate", "Valider les TAGs RCM / Safety (N° d'avis SAP)"),
    ("countermeasure", "Remplir le formulaire de contre-mesure"),
    ("tasks_exec", "Exécuter ses tâches / checklists"),
    ("confirm", "Confirmer les travaux de l'équipe"),
    ("checklists_manage", "Gérer les checklists CILT, les contre-mesures et la distribution des tâches"),
    ("docs_manage", "Gérer la documentation"),
    ("sga_board_edit", "Modifier le tableau SGA"),
    ("dashboard_global", "Tableau de bord global (périmètre)"),
    ("tbd_view", "Voir le tableau de bord de suivi AM"),
    ("tbd_edit", "Saisir les données du tableau de bord de suivi AM"),
    ("tasks_simulate", "Simuler l'exécution des checklists (rien n'est enregistré)"),
    ("tags_delete", "Supprimer les TAGs qu'il a lui-même créés"),
    ("tags_delete_all", "Supprimer tous les TAGs de ses usines"),
    ("audit_self", "Réaliser un self audit"),
    ("audit_pm", "Réaliser un audit Plant Manager"),
    ("audit_oe", "Réaliser un audit Groupe OE"),
    ("pdr_view", "Voir la gestion PDR"),
    ("pdr_request", "Créer une demande PDR"),
    ("pdr_validate", "Valider une demande PDR"),
    ("pdr_order", "Commander / réceptionner les PDR (magasin)"),
    ("settings", "Paramètres & utilisateurs"),
]
PERM_KEYS = [p[0] for p in PERMS]
ROLE_DEFAULTS = {
    "Administrateur": PERM_KEYS,
    "Opérateur": ["tags_create", "tags_move", "tasks_exec"],
    "Technicien": ["tags_create", "tags_move", "tasks_exec"],
    "Chef d'équipe Production": ["tags_create", "tags_move", "tasks_exec", "confirm", "tag_validate"],
    "Chef d'équipe Maintenance": ["tags_create", "tags_move", "tasks_exec", "confirm"],
    "Leader SGA": ["tags_create", "tags_move", "tasks_exec", "audit_self", "sga_board_edit"],
    "Plant Manager": ["tags_create", "dashboard_global", "audit_pm"],
    "Groupe OE": ["tags_create", "dashboard_global", "audit_oe"],
    "Responsable magasin": ["tags_create", "pdr_view", "pdr_order"],
    "Responsable maintenance": ["tags_create", "tags_move", "dashboard_global", "pdr_view", "pdr_request", "pdr_validate"],
    "Responsable méthode et fiabilité": ["tags_create", "tags_move", "dashboard_global", "checklists_manage", "countermeasure",
                                         "docs_manage", "pdr_view", "tbd_view"],
    "Expert ligne": ["tags_create", "tags_move", "pdr_view", "pdr_request"],
}

AUDIT_LEVELS = [
    {"key": "Self", "label": "Self audit", "perm": "audit_self", "color": "#1687e8",
     "who": "Chaque SGA s'auto-évalue", "scope": "Sa propre SGA"},
    {"key": "Plant Manager", "label": "Audit Plant Manager", "perm": "audit_pm", "color": "#f08a00",
     "who": "Le Plant Manager audite les SGA de son usine", "scope": "Toutes les SGA de l'usine"},
    {"key": "Groupe OE", "label": "Audit Groupe OE", "perm": "audit_oe", "color": "#d71920",
     "who": "L'équipe Groupe OE audite toutes les usines", "scope": "Global"},
]
AUDIT_THRESHOLD = 80
AUDIT_GRID = {
    1: [("Nettoyage initial réalisé sur tous les équipements de la SGA", None),
        ("Anomalies détectées et étiquetées (TAGs émis)", "tags_count"),
        ("Taux de traitement des étiquettes ≥ 80 %", "tag_rate"),
        ("Sources de contamination et zones difficiles d'accès identifiées", "soc_htr"),
        ("Standards provisoires de nettoyage et d'inspection rédigés", "sop_count"),
        ("Tableau SGA tenu à jour", "board_update"),
        ("Membres formés à la sécurité et aux règles d'étiquetage", None)],
    2: [("Sources de contamination éliminées ou maîtrisées", "soc_htr"),
        ("Zones difficiles d'accès améliorées", None),
        ("Temps de nettoyage / inspection réduit", "ci_time"),
        ("Contre-mesures en place pour les anomalies récurrentes", "cm_count"),
        ("Taux de traitement des étiquettes ≥ 80 %", "tag_rate"),
        ("Tableau SGA tenu à jour", "board_update"),
        ("Kaizens réalisés et documentés", None)],
    3: [("Standards CIL (nettoyage, inspection, lubrification) établis", "sop_count"),
        ("Checklists exécutées selon la fréquence prévue", "realization"),
        ("OPL créées et diffusées", "opl_count"),
        ("Points de lubrification identifiés et repérés", None),
        ("Transfert d'activités RCM → AM engagé", "transfer"),
        ("Respect des temps standards", "ci_time"),
        ("Tableau SGA tenu à jour", "board_update")],
}
AUDIT_GRID_DEFAULT = [
    ("Objectifs de l'étape atteints", None),
    ("Standards à jour et respectés", "sop_count"),
    ("Checklists exécutées selon la fréquence prévue", "realization"),
    ("Taux de traitement des étiquettes ≥ 80 %", "tag_rate"),
    ("Tableau SGA tenu à jour", "board_update"),
    ("Implication de toute l'équipe SGA", None),
]

PDR_STATUSES = ["Demandée", "Validée", "Commandée", "Réceptionnée", "Refusée"]
PDR_COLORS = {"Demandée": "#6b7480", "Validée": "#f08a00", "Commandée": "#1687e8",
              "Réceptionnée": "#17a45a", "Refusée": "#d71920"}

# ---------------------------------------------------------------------------
# Base de données
# ---------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS plants(
    id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
    city TEXT, status TEXT DEFAULT 'Actif');
CREATE TABLE IF NOT EXISTS lines(
    id INTEGER PRIMARY KEY AUTOINCREMENT, plant_id INTEGER NOT NULL REFERENCES plants(id) ON DELETE CASCADE,
    code TEXT, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sga(
    id INTEGER PRIMARY KEY AUTOINCREMENT, line_id INTEGER NOT NULL REFERENCES lines(id) ON DELETE CASCADE,
    name TEXT NOT NULL, description TEXT, am_step INTEGER DEFAULT 1, created_at TEXT);
CREATE TABLE IF NOT EXISTS equipment(
    id INTEGER PRIMARY KEY AUTOINCREMENT, line_id INTEGER NOT NULL REFERENCES lines(id) ON DELETE CASCADE,
    sga_id INTEGER REFERENCES sga(id) ON DELETE SET NULL, reference TEXT, name TEXT NOT NULL,
    position INTEGER DEFAULT 0, description TEXT);
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, username TEXT UNIQUE NOT NULL,
    email TEXT, role TEXT NOT NULL, password_hash TEXT NOT NULL, plant_id INTEGER REFERENCES plants(id),
    permissions TEXT, active INTEGER DEFAULT 1, must_change_password INTEGER DEFAULT 0,
    supervisor_id INTEGER REFERENCES users(id) ON DELETE SET NULL);
CREATE TABLE IF NOT EXISTS user_sga(
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, sga_id INTEGER REFERENCES sga(id) ON DELETE CASCADE,
    PRIMARY KEY(user_id, sga_id));
CREATE TABLE IF NOT EXISTS tags(
    id INTEGER PRIMARY KEY AUTOINCREMENT, tag_code TEXT UNIQUE, type TEXT NOT NULL, anomaly_type TEXT,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id), sga_id INTEGER, line_id INTEGER,
    organe TEXT, description TEXT NOT NULL, photo TEXT,
    observed_by INTEGER REFERENCES users(id), observed_at TEXT, created_at TEXT, ot_number TEXT,
    treated_by INTEGER REFERENCES users(id), treatment_start TEXT, resolved_at TEXT,
    status TEXT DEFAULT 'Nouveau', countermeasure TEXT,
    confirmed_by INTEGER, confirmed_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS tag_history(
    id INTEGER PRIMARY KEY AUTOINCREMENT, tag_id INTEGER REFERENCES tags(id) ON DELETE CASCADE,
    user_id INTEGER, from_status TEXT, to_status TEXT, comment TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS checklists(
    id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, name TEXT NOT NULL,
    equipment_id INTEGER NOT NULL REFERENCES equipment(id) ON DELETE CASCADE, organe TEXT,
    frequency TEXT DEFAULT 'Quotidienne', duration_min INTEGER DEFAULT 10, machine_state TEXT,
    people INTEGER DEFAULT 1, sop_url TEXT, activity_type TEXT DEFAULT 'AM',
    assigned_to INTEGER REFERENCES users(id), origin_tag_id INTEGER REFERENCES tags(id),
    countermeasure TEXT, transferred INTEGER DEFAULT 0, transfer_date TEXT,
    active INTEGER DEFAULT 1, created_at TEXT);
CREATE TABLE IF NOT EXISTS checklist_items(
    id INTEGER PRIMARY KEY AUTOINCREMENT, checklist_id INTEGER REFERENCES checklists(id) ON DELETE CASCADE,
    position INTEGER, text TEXT NOT NULL, organe TEXT, cil_type TEXT, tooling TEXT, duration_min INTEGER,
    frequency TEXT, last_due TEXT, last_assignee INTEGER);
CREATE TABLE IF NOT EXISTS tasks(
    id INTEGER PRIMARY KEY AUTOINCREMENT, checklist_id INTEGER REFERENCES checklists(id) ON DELETE CASCADE,
    assigned_to INTEGER REFERENCES users(id), due_date TEXT, status TEXT DEFAULT 'À réaliser',
    started_at TEXT, completed_at TEXT, duration_min INTEGER, confirmed_by INTEGER, confirmed_at TEXT,
    reject_comment TEXT);
CREATE TABLE IF NOT EXISTS task_items(
    id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER REFERENCES tasks(id) ON DELETE CASCADE,
    position INTEGER, text TEXT, ok INTEGER, validated_at TEXT, tag_id INTEGER, checklist_item_id INTEGER,
    organe TEXT, cil_type TEXT, tooling TEXT, duration_min INTEGER, frequency TEXT);
CREATE TABLE IF NOT EXISTS countermeasures(
    id INTEGER PRIMARY KEY AUTOINCREMENT, tag_id INTEGER, equipment_id INTEGER REFERENCES equipment(id) ON DELETE CASCADE,
    organe TEXT, countermeasure TEXT NOT NULL, tasks TEXT, cil_type TEXT, tooling TEXT, duration_min INTEGER,
    frequency TEXT, machine_state TEXT, people INTEGER DEFAULT 1, sop_url TEXT, activity_type TEXT DEFAULT 'AM',
    status TEXT DEFAULT 'À intégrer', checklist_id INTEGER, integrated_at TEXT, integrated_by INTEGER,
    created_by INTEGER, created_at TEXT);
CREATE TABLE IF NOT EXISTS documents(
    id INTEGER PRIMARY KEY AUTOINCREMENT, equipment_id INTEGER REFERENCES equipment(id) ON DELETE CASCADE,
    title TEXT NOT NULL, doc_type TEXT, version TEXT, owner TEXT, url TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS sga_board(
    sga_id INTEGER PRIMARY KEY REFERENCES sga(id) ON DELETE CASCADE,
    charte TEXT, objectifs TEXT, centrage TEXT, score_5s INTEGER, plan_5s TEXT, kaizen TEXT,
    mtbf TEXT, mttr TEXT, pertes_cadence TEXT, pannes TEXT, arrets_mineurs TEXT, preparatifs TEXT,
    updated_at TEXT, updated_by INTEGER);
CREATE TABLE IF NOT EXISTS audits(
    id INTEGER PRIMARY KEY AUTOINCREMENT, level TEXT, sga_id INTEGER REFERENCES sga(id) ON DELETE CASCADE,
    am_step INTEGER, auditor_id INTEGER, audit_date TEXT, score REAL, comment TEXT);
CREATE TABLE IF NOT EXISTS audit_items(
    id INTEGER PRIMARY KEY AUTOINCREMENT, audit_id INTEGER REFERENCES audits(id) ON DELETE CASCADE,
    criterion TEXT, note INTEGER, proof TEXT);
CREATE TABLE IF NOT EXISTS spare_parts(
    id INTEGER PRIMARY KEY AUTOINCREMENT, reference TEXT UNIQUE, designation TEXT, stock REAL DEFAULT 0,
    min_stock REAL DEFAULT 0, unit TEXT DEFAULT 'pcs', location TEXT);
CREATE TABLE IF NOT EXISTS pdr_requests(
    id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, part_id INTEGER REFERENCES spare_parts(id),
    designation TEXT, qty REAL, equipment_id INTEGER, tag_id INTEGER, requester_id INTEGER,
    status TEXT DEFAULT 'Demandée', comment TEXT, created_at TEXT, validated_by INTEGER, validated_at TEXT,
    ordered_at TEXT, expected_date TEXT, received_at TEXT);
"""


def connect():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def q(sql, args=(), one=False):
    cur = db().execute(sql, args)
    rows = cur.fetchall()
    return (rows[0] if rows else None) if one else rows


def ex(sql, args=()):
    cur = db().execute(sql, args)
    db().commit()
    return cur.lastrowid


def now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M")


def today():
    return dt.date.today()


def fmt_date(value, with_time=False):
    if not value:
        return "—"
    try:
        if len(value) > 10:
            d = dt.datetime.strptime(value[:16], "%Y-%m-%d %H:%M")
            return d.strftime("%d/%m/%Y %H:%M") if with_time else d.strftime("%d/%m/%Y")
        return dt.datetime.strptime(value, "%Y-%m-%d").strftime("%d/%m/%Y")
    except ValueError:
        return value


app.jinja_env.filters["d"] = fmt_date
app.jinja_env.filters["dt"] = lambda v: fmt_date(v, True)
app.jinja_env.filters["short"] = lambda n: (n or "").replace(" - CSD PET 4", "").replace("- CSD PET 4", "").strip()


# ---------------------------------------------------------------------------
# Initialisation de la base et données de départ
# ---------------------------------------------------------------------------
# Données de base réelles : usine Cobomi, ligne MOR_CA_CSD_PET4 et ses 26 équipements (références SAP).
# Désactivables avec la variable d'environnement SEED_BASE_DATA=0 (base totalement vide, à part l'administrateur).
BASE_PLANT = ("COB", "Cobomi", "Casablanca")
BASE_LINE = ("MOR_CA_CSD_PET4", "MOR_CA_CSD_PET4")
EQUIPMENT_COBOMI = [
    ("5001126", "ALIMENTATION DE PREFORMES"), ("5001127", "INSPECTRICE PREFORMES"),
    ("5001128", "RINCEUSE PREFORME"), ("5001129", "SOUFFLEUSE"),
    ("5001130", "INSPECTRICE BTLLES SOUFFLEES"), ("5001131", "SOUTIREUSE"),
    ("5001132", "VISSEUSE"), ("5001133", "MIXEUR"), ("5001134", "COBRIX"),
    ("5001135", "TRANSPORTEUR DE BOUCHONS"), ("5001136", "SECHEUR"),
    ("5001137", "INSPECTRICE NIVEAU"), ("5001138", "TRANSPORTEUR DE RECIPIENTS"),
    ("5001139", "ACCUMULATEUR"), ("5001140", "ETIQUETEUSE"), ("5001141", "INSPECTRICE ETIQUETTE"),
    ("5001142", "DATEUSE"), ("5001143", "FARDELEUSE"), ("5001144", "TRANSPORTEUR D'EMBALLAGES"),
    ("5001145", "ROBOT BOX"), ("5001146", "TRANSPORTEUR DE PALETTES"), ("5001147", "PALETTISEUR"),
    ("5001148", "STRECHEUSE"), ("5001149", "ETIQUETAGE PALETTE - CSD PET 4 LOGOPACK"),
    ("5001150", "IMPRIMANTE SICPA"), ("5001151", "STAT DE LUBRIF CONV A CHAINE"),
]


def _cols(conn, table):
    return {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()}


def migrate_62(conn, upgrade=False):
    """6.1 → 6.2 : checklists CILT par tâche, contre-mesures séparées, mot de passe à changer, validation RCM/Safety."""
    conn.executescript(SCHEMA)  # crée les nouvelles tables (countermeasures) si absentes
    adds = {"users": [("must_change_password", "INTEGER DEFAULT 0")],
            "checklist_items": [("organe", "TEXT"), ("cil_type", "TEXT"), ("tooling", "TEXT"), ("duration_min", "INTEGER"),
                                ("frequency", "TEXT"), ("last_due", "TEXT"), ("last_assignee", "INTEGER")],
            "task_items": [("checklist_item_id", "INTEGER"), ("organe", "TEXT"), ("cil_type", "TEXT"), ("tooling", "TEXT"),
                           ("duration_min", "INTEGER"), ("frequency", "TEXT")]}
    fresh_items = "frequency" not in _cols(conn, "checklist_items")
    for table, cols in adds.items():
        have = _cols(conn, table)
        for name, typ in cols:
            if name not in have:
                conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, typ))
    if fresh_items:
        # reprise des réglages de la checklist sur chacune de ses tâches
        for cl in conn.execute("SELECT * FROM checklists").fetchall():
            items = conn.execute("SELECT id FROM checklist_items WHERE checklist_id=?", (cl["id"],)).fetchall()
            per = max(1, round((cl["duration_min"] or 10) / max(1, len(items))))
            last = conn.execute("SELECT MAX(due_date) FROM tasks WHERE checklist_id=?", (cl["id"],)).fetchone()[0]
            for it in items:
                conn.execute("UPDATE checklist_items SET organe=?, frequency=?, duration_min=?, last_due=?, last_assignee=? WHERE id=?",
                             (cl["organe"], cl["frequency"] or "Hebdomadaire", per, last, cl["assigned_to"], it["id"]))
        # contre-mesures déjà enregistrées : reprises dans la nouvelle liste (déjà intégrées)
        for cl in conn.execute("SELECT * FROM checklists WHERE origin_tag_id IS NOT NULL").fetchall():
            if not conn.execute("SELECT 1 FROM countermeasures WHERE tag_id=?", (cl["origin_tag_id"],)).fetchone():
                pts = "\n".join(r[0] for r in conn.execute("SELECT text FROM checklist_items WHERE checklist_id=? ORDER BY position", (cl["id"],)))
                conn.execute("""INSERT INTO countermeasures(tag_id,equipment_id,organe,countermeasure,tasks,duration_min,frequency,
                                machine_state,people,sop_url,activity_type,status,checklist_id,integrated_at,created_at)
                                VALUES(?,?,?,?,?,?,?,?,?,?,?, 'Intégrée CIL', ?, ?, ?)""",
                             (cl["origin_tag_id"], cl["equipment_id"], cl["organe"], cl["countermeasure"] or cl["name"], pts,
                              cl["duration_min"], cl["frequency"], cl["machine_state"], cl["people"], cl["sop_url"],
                              cl["activity_type"], cl["id"], cl["created_at"], cl["created_at"]))
    # nouveau droit : validation des TAGs RCM / Safety pour les chefs d'équipe production (lors de la mise à jour)
    for u in [] if not upgrade else conn.execute("SELECT id, permissions FROM users WHERE role=?", ("Chef d'équipe Production",)).fetchall():
        perms = json.loads(u["permissions"] or "[]")
        if "tag_validate" not in perms:
            perms.append("tag_validate")
            conn.execute("UPDATE users SET permissions=? WHERE id=?", (json.dumps(perms), u["id"]))
    conn.commit()


def migrate_organes(conn):
    """Référentiel des organes par machine (codes SAP), complété à chaque démarrage sans rien supprimer."""
    conn.execute("""CREATE TABLE IF NOT EXISTS organes (
        id INTEGER PRIMARY KEY AUTOINCREMENT, equipment_id INTEGER NOT NULL REFERENCES equipment(id) ON DELETE CASCADE,
        code TEXT UNIQUE, name TEXT NOT NULL, position INTEGER DEFAULT 0, active INTEGER DEFAULT 1)""")
    # organes supprimés par l'administrateur : ils ne sont pas recréés au démarrage suivant
    conn.execute("CREATE TABLE IF NOT EXISTS organes_deleted(code TEXT PRIMARY KEY, deleted_at TEXT)")
    gone = {r[0] for r in conn.execute("SELECT code FROM organes_deleted").fetchall()}
    eq = {r[1]: r[0] for r in conn.execute("SELECT id, reference FROM equipment").fetchall()}
    per_eq = {}
    for eq_ref, code, name in ORGANES:
        pos = per_eq[eq_ref] = per_eq.get(eq_ref, 0) + 1   # ordre de l'organe sur sa machine
        if eq_ref in eq and code not in gone:
            conn.execute("INSERT OR IGNORE INTO organes(equipment_id, code, name, position) VALUES(?,?,?,?)",
                         (eq[eq_ref], code, name, pos))
    # ancien format « Désignation (code) » → « code · désignation »
    tables = [t for t in ("tags", "checklists", "checklist_items", "countermeasures", "task_items")
              if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()]
    for code, name in conn.execute("SELECT code, name FROM organes WHERE code IS NOT NULL").fetchall():
        for t in tables:  # noms de tables fixes (liste ci-dessus)
            conn.execute("UPDATE %s SET organe=? WHERE organe=?" % t, ("%s · %s" % (code, name), "%s (%s)" % (name, code)))
    conn.commit()


def migrate_multi_plant(conn):
    """Affectation des utilisateurs à une ou plusieurs usines, et éventuellement à certaines lignes de ces usines.
    Les données d'une usine ne sont visibles que par les personnes affectées à cette usine."""
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS user_plants(
        user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, plant_id INTEGER REFERENCES plants(id) ON DELETE CASCADE,
        PRIMARY KEY(user_id, plant_id));
    CREATE TABLE IF NOT EXISTS user_lines(
        user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, line_id INTEGER REFERENCES lines(id) ON DELETE CASCADE,
        PRIMARY KEY(user_id, line_id));""")
    if not conn.execute("SELECT 1 FROM meta WHERE key='multi_plant'").fetchone():
        plants = conn.execute("SELECT id FROM plants ORDER BY id").fetchall()
        if len(plants) == 1:
            # base mono-usine : les comptes existants sans usine sont rattachés à l'usine existante (Cobomi)
            conn.execute("UPDATE users SET plant_id=? WHERE plant_id IS NULL AND role!='Administrateur'", (plants[0][0],))
        conn.execute("INSERT OR IGNORE INTO user_plants(user_id, plant_id) SELECT id, plant_id FROM users WHERE plant_id IS NOT NULL")
        conn.execute("INSERT INTO meta(key, value) VALUES('multi_plant', '1')")
    conn.commit()


def migrate_owner_edit(conn):
    """Modification d'un TAG par la personne qui l'a lancé : usine par usine (activée pour CBGS)."""
    pcols = [r[1] for r in conn.execute("PRAGMA table_info(plants)").fetchall()]
    if "owner_edit" not in pcols:
        conn.execute("ALTER TABLE plants ADD COLUMN owner_edit INTEGER DEFAULT 1")
    tcols = [r[1] for r in conn.execute("PRAGMA table_info(tags)").fetchall()]
    if "created_by" not in tcols:
        conn.execute("ALTER TABLE tags ADD COLUMN created_by INTEGER")
        # TAGs existants : l'auteur est la personne de la 1re ligne de l'historique (création)
        conn.execute("UPDATE tags SET created_by=(SELECT h.user_id FROM tag_history h WHERE h.tag_id=tags.id ORDER BY h.id LIMIT 1)")
    if not conn.execute("SELECT 1 FROM meta WHERE key='owner_edit_cbgs'").fetchone():
        conn.execute("UPDATE plants SET owner_edit=1 WHERE UPPER(code)='CBGS' OR UPPER(name)='CBGS'")
        conn.execute("INSERT INTO meta(key, value) VALUES('owner_edit_cbgs', '1')")
    if not conn.execute("SELECT 1 FROM meta WHERE key='owner_edit_all'").fetchone():
        # chacun peut modifier les TAGs qu'il a créés, dans toutes les usines (réglable ensuite par usine)
        conn.execute("UPDATE plants SET owner_edit=1")
        conn.execute("INSERT INTO meta(key, value) VALUES('owner_edit_all', '1')")
    conn.commit()


def migrate_photo_archive(conn):
    """Archivage des photos des TAGs traités : téléchargées en .zip puis retirées de la base pour libérer de la place."""
    tcols = [r[1] for r in conn.execute("PRAGMA table_info(tags)").fetchall()]
    if "photo_archived" not in tcols:
        conn.execute("ALTER TABLE tags ADD COLUMN photo_archived TEXT")
    conn.execute("""CREATE TABLE IF NOT EXISTS photo_exports(
        id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, created_by INTEGER, label TEXT,
        items TEXT, n INTEGER, size INTEGER, downloaded_at TEXT, deleted_at TEXT)""")
    conn.commit()


def _seed_plant_lines(conn, meta_key, lines, plant=None):
    """Crée une fois (repère meta_key) l'usine (CBGS par défaut), les lignes données et leurs équipements, sans rien modifier
    d'existant ; les organes sont ajoutés ensuite par migrate_organes."""
    if os.environ.get("SEED_BASE_DATA", "1") == "0" or conn.execute("SELECT 1 FROM meta WHERE key=?", (meta_key,)).fetchone():
        return
    plant = plant or CBGS_PLANT
    p = conn.execute("SELECT id FROM plants WHERE UPPER(code)=? OR UPPER(name)=? OR UPPER(name) LIKE ?",
                     (plant[0], plant[1].upper(), plant[1].upper() + " %")).fetchone()
    plant_id = p[0] if p else conn.execute("INSERT INTO plants(code, name, city) VALUES(?,?,?)", plant).lastrowid
    for (code, name), equipment in lines:
        l = conn.execute("SELECT id FROM lines WHERE plant_id=? AND (code=? OR UPPER(name)=?)", (plant_id, code, name.upper())).fetchone()
        line_id = l[0] if l else conn.execute("INSERT INTO lines(plant_id, code, name) VALUES(?,?,?)", (plant_id, code, name)).lastrowid
        for pos, (ref, ename) in enumerate(equipment, 1):
            if not conn.execute("SELECT 1 FROM equipment WHERE reference=?", (ref,)).fetchone():
                conn.execute("INSERT INTO equipment(line_id, sga_id, reference, name, position) VALUES(?,?,?,?,?)",
                             (line_id, None, ref, ename, pos))
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?)", (meta_key, now()))
    conn.commit()


def seed_cbgs(conn):
    """Usine CBGS : ligne RGB2, puis ligne PET KRONES et Utilités (air comprimé HP)."""
    _seed_plant_lines(conn, "seed_cbgs_rgb2", [(RGB2_LINE, RGB2_EQUIPMENT)])
    _seed_plant_lines(conn, "seed_cbgs_pet2_utl", [(PET2_LINE, PET2_EQUIPMENT), (UTL_LINE, UTL_EQUIPMENT)])
    _seed_plant_lines(conn, "seed_abco_watr", [(WATR_LINE, WATR_EQUIPMENT)], plant=ABCO_PLANT)
    _seed_plant_lines(conn, "seed_cobomi_water_pet1", [(WP1_LINE, WP1_EQUIPMENT)], plant=BASE_PLANT)


def organe_label(o):
    """Libellé enregistré sur les TAGs, checklists et contre-mesures : « code · désignation », comme les machines."""
    return "%s · %s" % (o["code"], o["name"]) if o["code"] else o["name"]


def migrate_63(conn, upgrade=False):
    """6.2 → 6.3 : chaque opérateur / technicien est rattaché directement à son chef d'équipe."""
    if "supervisor_id" not in _cols(conn, "users"):
        conn.execute("ALTER TABLE users ADD COLUMN supervisor_id INTEGER")
        upgrade = True
    if upgrade:
        # proposition de départ : le chef d'équipe unique partageant une SGA avec l'opérateur / le technicien
        for role, chef_role in (("Opérateur", "Chef d'équipe Production"), ("Technicien", "Chef d'équipe Maintenance")):
            for u in conn.execute("SELECT id FROM users WHERE role=? AND supervisor_id IS NULL", (role,)).fetchall():
                chefs = conn.execute("""SELECT DISTINCT c.id FROM users c JOIN user_sga a ON a.user_id=c.id JOIN user_sga b ON b.sga_id=a.sga_id
                                        WHERE b.user_id=? AND c.role=? AND c.active=1""", (u["id"], chef_role)).fetchall()
                if len(chefs) == 1:
                    conn.execute("UPDATE users SET supervisor_id=? WHERE id=?", (chefs[0]["id"], u["id"]))
    conn.commit()


def migrate_doc_files(conn):
    """PDF stockés dans l'application (documents) et document lié à chaque tâche de checklist."""
    for table, col in (("documents", "file TEXT"), ("documents", "size INTEGER"), ("checklist_items", "doc_id INTEGER")):
        cols = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()]
        if col.split()[0] not in cols:
            conn.execute("ALTER TABLE %s ADD COLUMN %s" % (table, col))
    conn.commit()


def migrate_cl_people(conn):
    """Plusieurs responsables par checklist + « situation attendue » sur chaque tâche (sans toucher aux données)."""
    conn.execute("""CREATE TABLE IF NOT EXISTS checklist_people(
        checklist_id INTEGER NOT NULL REFERENCES checklists(id) ON DELETE CASCADE,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, PRIMARY KEY(checklist_id, user_id))""")
    for table in ("checklist_items", "task_items"):
        cols = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % table).fetchall()]
        if "expected" not in cols:
            conn.execute("ALTER TABLE %s ADD COLUMN expected TEXT" % table)
        if "people" not in cols:
            conn.execute("ALTER TABLE %s ADD COLUMN people INTEGER" % table)
        if table == "task_items" and "actual_min" not in cols:
            conn.execute("ALTER TABLE task_items ADD COLUMN actual_min INTEGER")   # durée réelle déclarée pour ce point
    if not conn.execute("SELECT 1 FROM meta WHERE key='item_people'").fetchone():
        # nombre de personnes : passe de la checklist à chaque tâche
        conn.execute("UPDATE checklist_items SET people=COALESCE((SELECT c.people FROM checklists c WHERE c.id=checklist_items.checklist_id), 1) "
                     "WHERE people IS NULL")
        conn.execute("INSERT INTO meta(key, value) VALUES('item_people', '1')")
    if not conn.execute("SELECT 1 FROM meta WHERE key='cl_people'").fetchone():
        conn.execute("INSERT OR IGNORE INTO checklist_people(checklist_id, user_id) SELECT id, assigned_to FROM checklists "
                     "WHERE assigned_to IS NOT NULL AND assigned_to IN (SELECT id FROM users)")
        conn.execute("INSERT INTO meta(key, value) VALUES('cl_people', '1')")
    conn.commit()


def migrate_cm_actions(conn):
    """Contre-mesures : 4 suites possibles (CIL, PMP, action RCM, sensibilisation) et leurs statuts."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(countermeasures)").fetchall()]
    for col in ("cm_action TEXT", "pm02_order TEXT", "action_owner INTEGER", "action_at TEXT", "action_by INTEGER"):
        if col.split()[0] not in cols:
            conn.execute("ALTER TABLE countermeasures ADD COLUMN " + col)
    conn.execute("UPDATE countermeasures SET status='Intégrée CIL', cm_action='CIL' WHERE status='Intégrée'")
    conn.commit()


def _norm_name(v):
    import unicodedata
    return " ".join(unicodedata.normalize("NFKD", v or "").encode("ascii", "ignore").decode().lower().split())


def import_users_wp1(conn):
    """Une fois : SGA1/2/3 de la ligne WATER PET1 (Cobomi), machines rattachées, chefs d'équipe et opérateurs avec leur chef.
    Sans rien modifier d'existant (identifiant déjà pris = personne gardée telle quelle). Le mot de passe provisoire vient de
    la variable d'environnement IMPORT_USERS_PASSWORD (changement obligatoire à la première connexion) ; tant qu'elle
    n'est pas définie, rien n'est créé."""
    if conn.execute("SELECT 1 FROM meta WHERE key='import_users_wp1'").fetchone():
        return
    pwd = os.environ.get("IMPORT_USERS_PASSWORD", "")
    if not pwd:
        return
    from users_import_wp1 import WP1_SGA, WP1_TEAM
    line = conn.execute("SELECT id, plant_id FROM lines WHERE code=?", (WP1_LINE[0],)).fetchone()
    if not line:
        return
    line_id, plant_id = line[0], line[1]
    stamp = now()
    sga = {}
    for name, refs in WP1_SGA.items():
        r = conn.execute("SELECT id FROM sga WHERE line_id=? AND UPPER(name)=?", (line_id, name)).fetchone()
        sga[name] = r[0] if r else conn.execute("INSERT INTO sga(line_id, name, created_at) VALUES(?,?,?)", (line_id, name, stamp)).lastrowid
        for ref in refs:
            conn.execute("UPDATE equipment SET sga_id=? WHERE line_id=? AND reference=? AND sga_id IS NULL", (sga[name], line_id, ref))
    chef = None
    for nom, prenom, kind, sg, login in WP1_TEAM:
        role = "Chef d'équipe Production" if kind == "chef" else "Opérateur"
        full = " ".join(w.capitalize() for w in (nom + " " + prenom).split())
        ex_u = conn.execute("SELECT id FROM users WHERE LOWER(username)=?", (login.lower(),)).fetchone()
        if ex_u:
            uid = ex_u[0]
        else:
            uid = conn.execute("INSERT INTO users(name, username, role, password_hash, plant_id, permissions, active, must_change_password) "
                               "VALUES(?,?,?,?,?,?,1,1)", (full, login, role, generate_password_hash(pwd), plant_id,
                                                          json.dumps(ROLE_DEFAULTS[role]))).lastrowid
            conn.execute("INSERT OR IGNORE INTO user_plants(user_id, plant_id) VALUES(?,?)", (uid, plant_id))
            conn.execute("INSERT OR IGNORE INTO user_lines(user_id, line_id) VALUES(?,?)", (uid, line_id))
            if sg:
                conn.execute("INSERT OR IGNORE INTO user_sga(user_id, sga_id) VALUES(?,?)", (uid, sga[sg]))
            if kind == "op" and chef:
                conn.execute("UPDATE users SET supervisor_id=? WHERE id=?", (chef, uid))
        if kind == "chef":
            chef = uid
    conn.execute("INSERT INTO meta(key, value) VALUES('import_users_wp1', ?)", (stamp,))
    conn.commit()


def import_tags_abco(conn):
    """Import unique des TAGs historiques d'ABCO (fichier Tags Oujda). Les personnes sont retrouvées par leur nom ;
    une personne absente de la plateforme est créée en compte désactivé (à activer par l'administrateur).
    Un TAG déjà présent (même machine, même description, même date) n'est pas recréé."""
    if os.environ.get("SEED_BASE_DATA", "1") == "0" or conn.execute("SELECT 1 FROM meta WHERE key='import_tags_abco'").fetchone():
        return
    from tags_import_abco import TAGS_ABCO
    eq = {r[1]: r for r in conn.execute("SELECT e.id, e.reference, e.line_id, e.sga_id, l.plant_id FROM equipment e "
                                        "JOIN lines l ON l.id=e.line_id").fetchall()}
    if not all(t[2] in eq for t in TAGS_ABCO):
        return                                    # ligne ABCO pas encore créée : on réessaiera au prochain démarrage
    plant_id = eq[TAGS_ABCO[0][2]][4]
    users = conn.execute("SELECT id, name FROM users").fetchall()
    people = {}

    def person(name):
        key = _norm_name(name)
        if key in people:
            return people[key]
        toks = set(key.split())
        exact = [u[0] for u in users if _norm_name(u[1]) == key]
        loose = [u[0] for u in users if toks and toks <= set(_norm_name(u[1]).split())]
        uid = exact[0] if exact else (loose[0] if len(loose) == 1 else None)
        if uid is None:
            base = "abco." + re.sub(r"[^a-z0-9]+", ".", key).strip(".")
            uname, n = base, 1
            while conn.execute("SELECT 1 FROM users WHERE username=?", (uname,)).fetchone():
                n += 1
                uname = "%s%d" % (base, n)
            uid = conn.execute("INSERT INTO users(name, username, role, password_hash, plant_id, active, must_change_password) "
                               "VALUES(?,?,?,?,?,0,1)", (name, uname, "Opérateur", generate_password_hash(secrets.token_urlsafe(24)),
                                                         plant_id)).lastrowid
            conn.execute("INSERT OR IGNORE INTO user_plants(user_id, plant_id) VALUES(?,?)", (uid, plant_id))
        people[key] = uid
        return uid

    stamp = now()
    n = conn.execute("SELECT COALESCE(MAX(id),0) FROM tags").fetchone()[0]
    for typ, anomaly, ref, organe, desc, observer, observed, created, status, resolved in sorted(TAGS_ABCO, key=lambda t: t[6]):
        e = eq[ref]
        if conn.execute("SELECT 1 FROM tags WHERE equipment_id=? AND description=? AND observed_at=? AND type=?",
                        (e[0], desc, observed, typ)).fetchone():
            continue
        n += 1
        code = "TAG-%04d" % n
        while conn.execute("SELECT 1 FROM tags WHERE tag_code=?", (code,)).fetchone():
            n += 1
            code = "TAG-%04d" % n
        tid = conn.execute("""INSERT INTO tags(tag_code, type, anomaly_type, equipment_id, sga_id, line_id, organe, description,
                 observed_by, observed_at, created_at, ot_number, treatment_start, resolved_at, status, updated_at)
                 VALUES(?,?,?,?,?,?,?,?,?,?,?,'',?,?,?,?)""",
                           (code, typ, anomaly, e[0], e[3], e[2], organe, desc, person(observer), observed, created + " 08:00",
                            observed if status in ("En cours", "Traité") else None, (resolved + " 17:00") if resolved else None,
                            status, stamp)).lastrowid
        conn.execute("INSERT INTO tag_history(tag_id, user_id, from_status, to_status, comment, at) VALUES(?,?,?,?,?,?)",
                     (tid, None, None, status, "TAG importé (historique ABCO, fichier Tags Oujda)", stamp))
    conn.execute("INSERT INTO meta(key, value) VALUES('import_tags_abco', ?)", (stamp,))
    conn.commit()


def migrate_treat_comment(conn):
    """Commentaire saisi par la personne qui passe un TAG en « Traité »."""
    if "treat_comment" not in [r[1] for r in conn.execute("PRAGMA table_info(tags)").fetchall()]:
        conn.execute("ALTER TABLE tags ADD COLUMN treat_comment TEXT")
    conn.commit()


def migrate_i18n(conn):
    """Langue de l'interface choisie par chaque utilisateur (colonne ajoutée si absente)."""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "lang" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN lang TEXT")
    conn.commit()


def migrate_tbd(conn):
    """Valeurs saisies du tableau de bord de suivi AM (table créée si absente, sans toucher au reste)."""
    conn.execute("""CREATE TABLE IF NOT EXISTS tbd_values(
        id INTEGER PRIMARY KEY AUTOINCREMENT, metric TEXT NOT NULL, sga_id INTEGER NOT NULL REFERENCES sga(id) ON DELETE CASCADE,
        equipment_id INTEGER NOT NULL DEFAULT 0, period TEXT NOT NULL, value REAL, updated_by INTEGER, updated_at TEXT,
        UNIQUE(metric, sga_id, equipment_id, period))""")
    conn.commit()


def migrate_concours(conn):
    """Concours de nom de l'application (tables créées si absentes, sans toucher au reste)."""
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS contest_names (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, reason TEXT, user_id INTEGER REFERENCES users(id),
        hidden INTEGER DEFAULT 0, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS contest_votes (
        user_id INTEGER PRIMARY KEY REFERENCES users(id), name_id INTEGER NOT NULL REFERENCES contest_names(id),
        voted_at TEXT NOT NULL);
    INSERT OR IGNORE INTO meta(key, value) VALUES('contest_phase', 'propositions');
    """)
    conn.commit()


def init_db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    if os.path.exists(DB):
        conn = connect()
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        except sqlite3.Error:
            row = None
        if row and row[0] == SCHEMA_VERSION:
            sap.migrate(conn)
            migrate_62(conn)
            migrate_63(conn)
            migrate_multi_plant(conn)
            seed_cbgs(conn)
            migrate_owner_edit(conn)
            migrate_photo_archive(conn)
            migrate_organes(conn)
            migrate_concours(conn)
            migrate_tbd(conn)
            migrate_i18n(conn)
            migrate_doc_files(conn)
            migrate_cl_people(conn)
            migrate_cm_actions(conn)
            import_tags_abco(conn)
            import_users_wp1(conn)
            migrate_treat_comment(conn)
            conn.close()
            return
        if row and row[0] in MIGRATABLE_VERSIONS:
            sap.migrate(conn)
            migrate_62(conn, upgrade=row[0] in ("6.0", "6.1"))
            migrate_63(conn, upgrade=True)
            migrate_multi_plant(conn)
            seed_cbgs(conn)
            migrate_owner_edit(conn)
            migrate_photo_archive(conn)
            migrate_organes(conn)
            migrate_concours(conn)
            migrate_tbd(conn)
            migrate_i18n(conn)
            migrate_doc_files(conn)
            migrate_cl_people(conn)
            migrate_cm_actions(conn)
            import_tags_abco(conn)
            import_users_wp1(conn)
            migrate_treat_comment(conn)
            conn.execute("UPDATE meta SET value=? WHERE key='schema'", (SCHEMA_VERSION,))
            conn.commit()
            conn.close()
            print("Base mise à jour en version", SCHEMA_VERSION, "(données conservées)")
            return
        conn.close()
        raise SystemExit("La base %s n'est pas une base MAKINTI %s. Elle n'a pas été modifiée : "
                         "déplacez-la ou indiquez un autre DATA_DIR." % (DB, SCHEMA_VERSION))
    conn = connect()
    conn.executescript(SCHEMA)
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema',?)", (SCHEMA_VERSION,))
    seed(conn)
    sap.migrate(conn)
    migrate_62(conn)
    migrate_63(conn)
    migrate_multi_plant(conn)
    seed_cbgs(conn)
    migrate_owner_edit(conn)
    migrate_photo_archive(conn)
    migrate_organes(conn)
    migrate_concours(conn)
    migrate_tbd(conn)
    migrate_i18n(conn)
    migrate_doc_files(conn)
    migrate_cl_people(conn)
    migrate_cm_actions(conn)
    import_tags_abco(conn)
    import_users_wp1(conn)
    migrate_treat_comment(conn)
    conn.commit()
    conn.close()


def seed(conn):
    """Première installation : compte administrateur + données de base (sans aucune donnée d'exemple)."""
    password = ADMIN_PASSWORD
    if not password:
        import secrets as _secrets
        password = _secrets.token_urlsafe(12)
        print("=" * 70)
        print(" Compte administrateur créé : %s" % ADMIN_USER)
        print(" Mot de passe provisoire    : %s" % password)
        print(" (définissez ADMIN_PASSWORD pour le choisir vous-même ; changez-le après connexion)")
        print("=" * 70)
    plant_id = None
    if os.environ.get("SEED_BASE_DATA", "1") != "0":
        cur = conn.execute("INSERT INTO plants(code,name,city) VALUES(?,?,?)", BASE_PLANT)
        plant_id = cur.lastrowid
        cur = conn.execute("INSERT INTO lines(plant_id,code,name) VALUES(?,?,?)", (plant_id,) + BASE_LINE)
        line_id = cur.lastrowid
        for pos, (ref, name) in enumerate(EQUIPMENT_COBOMI, 1):
            full = name if "CSD PET 4" in name else name + " - CSD PET 4"
            conn.execute("INSERT INTO equipment(line_id,sga_id,reference,name,position) VALUES(?,?,?,?,?)",
                         (line_id, None, ref, full, pos))
    conn.execute("INSERT INTO users(name,username,email,role,password_hash,plant_id,permissions,active) VALUES(?,?,?,?,?,?,?,1)",
                 (ADMIN_NAME, ADMIN_USER, ADMIN_EMAIL, "Administrateur", generate_password_hash(password), plant_id,
                  json.dumps(ROLE_DEFAULTS["Administrateur"])))
    conn.execute("UPDATE users SET must_change_password=1 WHERE username=?", (ADMIN_USER,))




# ---------------------------------------------------------------------------
# Authentification, droits et périmètre
# ---------------------------------------------------------------------------
@app.before_request
def load_user():
    g.user = None
    g.perms = set()
    if request.endpoint in ("static", "healthz"):
        return
    uid = session.get("uid")
    if uid:
        u = q("SELECT * FROM users WHERE id=? AND active=1", (uid,), one=True)
        if u:
            g.user = u
            g.perms = set(PERM_KEYS) if u["role"] == "Administrateur" else set(json.loads(u["permissions"] or "[]"))
    if g.user is None and request.endpoint not in ("login", "static", "service_worker", "healthz", "set_lang"):
        return redirect(url_for("login", next=request.path))
    if g.user is not None and g.user["must_change_password"] and request.endpoint not in (
            "account", "logout", "static", "service_worker", "healthz", "uploads"):
        return redirect(url_for("account"))


def can(perm):
    return g.user is not None and (g.user["role"] == "Administrateur" or perm in g.perms)


def is_admin():
    return g.user is not None and g.user["role"] == "Administrateur"


def require(perm):
    def deco(f):
        @wraps(f)
        def wrapper(*a, **kw):
            if not can(perm):
                abort(403)
            return f(*a, **kw)
        return wrapper
    return deco


# --- Cloisonnement par usine -------------------------------------------------
# Un utilisateur est affecté à une ou plusieurs usines (user_plants) et, s'il le faut, à certaines lignes de ces
# usines (user_lines). Sans ligne choisie pour une usine, il voit toutes les lignes de cette usine.
# Il ne voit jamais les données d'une usine à laquelle il n'est pas affecté.
# Seul l'administrateur voit toutes les usines (ainsi qu'un compte « Groupe OE » affecté à aucune usine).
def _scope_cache():
    if "scope_cache" not in g:
        g.scope_cache = {}
    return g.scope_cache


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def user_plant_ids(u=None):
    u = u or g.user
    c, key = _scope_cache(), ("plants", u["id"])
    if key not in c:
        c[key] = [r["plant_id"] for r in q("SELECT up.plant_id FROM user_plants up JOIN plants p ON p.id=up.plant_id "
                                           "WHERE up.user_id=? ORDER BY p.name", (u["id"],))]
    return c[key]


def user_line_ids(u=None):
    u = u or g.user
    return [r["line_id"] for r in q("SELECT line_id FROM user_lines WHERE user_id=?", (u["id"],))]


def is_global(u=None):
    u = u or g.user
    return u["role"] == "Administrateur" or (u["role"] == "Groupe OE" and not user_plant_ids(u))


def allowed_plant_ids(u=None):
    """None = toutes les usines ; sinon les usines de l'utilisateur."""
    u = u or g.user
    return None if is_global(u) else user_plant_ids(u)


def allowed_line_ids(u=None):
    """None = toutes les lignes ; sinon les lignes visibles (lignes choisies, ou toutes les lignes de chaque usine)."""
    u = u or g.user
    if is_global(u):
        return None
    c, key = _scope_cache(), ("lines", u["id"])
    if key not in c:
        out = []
        plants = user_plant_ids(u)
        if plants:
            chosen = {r["id"]: r["plant_id"] for r in q("SELECT l.id, l.plant_id FROM user_lines ul JOIN lines l ON l.id=ul.line_id "
                                                        "WHERE ul.user_id=?", (u["id"],))}
            restricted = set(chosen.values())
            pc, pa = in_clause("plant_id", plants)
            for l in q("SELECT id, plant_id FROM lines WHERE " + pc, pa):
                if l["plant_id"] not in restricted or l["id"] in chosen:
                    out.append(l["id"])
        c[key] = out
    return c[key]


def line_allowed(line_id, u=None):
    ids = allowed_line_ids(u)
    return ids is None or _int(line_id) in ids


def plant_allowed(plant_id, u=None):
    ids = allowed_plant_ids(u)
    return ids is None or _int(plant_id) in ids


def ensure_line(line_id):
    """Élément d'une ligne / usine hors du périmètre : traité comme inexistant."""
    if not line_allowed(line_id):
        abort(404)


def wide_role(u=None):
    """Profils qui voient toutes les données de leurs lignes (et pas seulement de leurs SGA)."""
    u = u or g.user
    return u["role"] in PLANT_ROLES or u["role"] in GLOBAL_ROLES


def scope_sga_ids(u=None):
    """None = toutes les SGA ; sinon liste d'identifiants (toujours limitée aux lignes / usines de l'utilisateur)."""
    u = u or g.user
    c, key = _scope_cache(), ("sga", u["id"])
    if key in c:
        return c[key]
    lines = allowed_line_ids(u)
    if lines is None:
        res = None
    else:
        lc, la = in_clause("line_id", lines)
        in_lines = {r["id"] for r in q("SELECT id FROM sga WHERE " + lc, la)}
        if wide_role(u):
            res = sorted(in_lines)
        elif u["role"] in CHEF_ROLES:
            # ses propres SGA + les SGA des membres de son équipe
            res = [r["sga_id"] for r in q("""SELECT sga_id FROM user_sga WHERE user_id=? UNION
                                             SELECT us.sga_id FROM user_sga us JOIN users m ON m.id=us.user_id
                                             WHERE m.supervisor_id=? AND m.active=1""", (u["id"], u["id"])) if r["sga_id"] in in_lines]
        else:
            res = [r["sga_id"] for r in q("SELECT sga_id FROM user_sga WHERE user_id=?", (u["id"],)) if r["sga_id"] in in_lines]
    c[key] = res
    return res


def data_scope(line_col, sga_col):
    """Clause SQL des données visibles : par ligne pour les profils usine, par SGA pour les autres."""
    if wide_role():
        return in_clause(line_col, allowed_line_ids())
    return in_clause(sga_col, scope_sga_ids())


def in_data_scope(line_id, sga_id):
    if not line_allowed(line_id):
        return False
    if wide_role():
        return True
    ids = scope_sga_ids()
    return ids is None or sga_id in ids


def users_scope(col="u.id"):
    """Personnes visibles : celles qui partagent au moins une usine avec l'utilisateur connecté."""
    plants = allowed_plant_ids()
    if plants is None:
        return "1=1", []
    if not plants:
        return "1=0", []
    pc, pa = in_clause("plant_id", plants)
    return "%s IN (SELECT user_id FROM user_plants WHERE %s)" % (col, pc), pa


def scoped_plants():
    pc, pa = in_clause("id", allowed_plant_ids())
    return q("SELECT * FROM plants WHERE " + pc + " ORDER BY name", pa)


def scoped_lines():
    lc, la = in_clause("l.id", allowed_line_ids())
    return q("SELECT l.*, p.name plant_name FROM lines l JOIN plants p ON p.id=l.plant_id WHERE " + lc +
             " ORDER BY p.name, l.name", la)


def in_clause(col, ids):
    if ids is None:
        return "1=1", []
    if not ids:
        return "1=0", []
    return "%s IN (%s)" % (col, ",".join("?" * len(ids))), list(ids)


def scoped_sgas():
    clause, args = in_clause("s.id", scope_sga_ids())
    return q("SELECT s.*, l.name line_name, l.plant_id, p.name plant_name FROM sga s JOIN lines l ON l.id=s.line_id "
             "JOIN plants p ON p.id=l.plant_id WHERE " + clause + " ORDER BY s.name", args)


def filter_options(f):
    """Listes des filtres en cascade : usine → lignes de cette usine → SGA de la ligne → machines (de la ligne / SGA)."""
    plant, line, sga = str(f.get("plant") or ""), str(f.get("line") or ""), str(f.get("sga") or "")
    lines = [l for l in scoped_lines() if not plant or str(l["plant_id"]) == plant]
    line_ids = {l["id"] for l in lines}
    if line.isdigit() and int(line) in line_ids:
        line_ids = {int(line)}
    sgas = [x for x in scoped_sgas() if x["line_id"] in line_ids]
    equipment = [e for e in scoped_equipment() if e["line_id"] in line_ids and (not sga or str(e["sga_id"]) == sga)]
    return dict(plants=scoped_plants(), lines=lines, sgas=sgas, equipment=equipment)


# --- Filtres mémorisés (session) et période ---------------------------------
PERIOD_KINDS = [("", "Toute période"), ("annee", "Année"), ("trimestre", "Trimestre"), ("mois", "Mois"), ("jour", "Jour"), ("plage", "Du … au …")]
PERIOD_KEYS = ("per", "year", "quarter", "month", "day", "dfrom", "dto")
GEO_KEYS = ("plant", "line", "sga", "equipment")


def page_filters(keys, defaults=None):
    """Filtres d'une page : lus dans l'adresse quand le formulaire est envoyé, sinon repris de la session.
    Ils restent mémorisés d'une page à l'autre jusqu'à ce que la personne les change ; la connexion les remet à zéro.
    « Réinitialiser » (?_reset=1) les efface tous."""
    keys = tuple(dict.fromkeys(tuple(keys)))
    store = session.get("filters") or {}
    if request.args.get("_reset"):
        store = {}
    elif request.args.get("_f"):          # formulaire de filtres envoyé : toutes ses valeurs (vides comprises)
        for k in keys:
            store[k] = (request.args.get(k) or "").strip()[:100]
    else:                                 # lien (onglet, raccourci) : seules les valeurs données changent
        for k in keys:
            if k in request.args:
                store[k] = (request.args.get(k) or "").strip()[:100]
    f = {k: store.get(k, "") for k in keys}
    for k, v in (defaults or {}).items():
        if not f.get(k) and k not in store:
            f[k] = v
    # lien vers une machine / SGA / ligne précise : ses parents suivent (usine, ligne, SGA)
    if not request.args.get("_f") and not request.args.get("_reset"):
        if "equipment" in keys and request.args.get("equipment"):
            e = next((x for x in scoped_equipment() if str(x["id"]) == request.args["equipment"]), None)
            if e:
                f["plant"], f["line"] = str(e["plant_id"]), str(e["line_id"])
                if "sga" in keys:
                    f["sga"] = str(e["sga_id"] or "") if f.get("sga") and str(e["sga_id"]) != f["sga"] else f.get("sga", "")
        elif "sga" in keys and request.args.get("sga"):
            sg = next((x for x in scoped_sgas() if str(x["id"]) == request.args["sga"]), None)
            if sg:
                f["line"] = str(sg["line_id"])
                f["plant"] = str(next((l["plant_id"] for l in scoped_lines() if l["id"] == sg["line_id"]), f.get("plant", "")))
        elif "line" in keys and request.args.get("line"):
            ln = next((l for l in scoped_lines() if str(l["id"]) == request.args["line"]), None)
            if ln and "plant" in keys:
                f["plant"] = str(ln["plant_id"])
    # cascade : une ligne hors de l'usine, une SGA hors de la ligne, une machine hors de la SGA sont oubliées
    if any(k in keys for k in GEO_KEYS):
        lines = {str(l["id"]): l for l in scoped_lines()}
        if f.get("plant") and f["plant"] not in {str(p["id"]) for p in scoped_plants()}:
            f["plant"] = ""
        if f.get("line") and (f["line"] not in lines or (f.get("plant") and str(lines[f["line"]]["plant_id"]) != f["plant"])):
            f["line"] = ""
        if f.get("sga"):
            sg = next((x for x in scoped_sgas() if str(x["id"]) == f["sga"]), None)
            if not sg or (f.get("line") and str(sg["line_id"]) != f["line"]) or (f.get("plant") and str(lines.get(str(sg["line_id"]), {"plant_id": ""})["plant_id"]) != f["plant"]):
                f["sga"] = ""
        if f.get("equipment"):
            opts = filter_options(f)
            if f["equipment"] not in {str(e["id"]) for e in opts["equipment"]}:
                f["equipment"] = ""
    if "per" in keys:
        T = today()
        if f.get("per") not in dict(PERIOD_KINDS):
            f["per"] = ""
        if f["per"] in ("annee", "trimestre") and not (f.get("year") or "").isdigit():
            f["year"] = str(T.year)
        if f["per"] == "trimestre" and f.get("quarter") not in ("1", "2", "3", "4"):
            f["quarter"] = str((T.month - 1) // 3 + 1)
        if f["per"] == "mois" and not re.match(r"^\d{4}-\d{2}$", f.get("month") or ""):
            f["month"] = T.strftime("%Y-%m")
        if f["per"] == "jour" and not re.match(r"^\d{4}-\d{2}-\d{2}$", f.get("day") or ""):
            f["day"] = T.isoformat()
    for k in keys:
        store[k] = f[k]
    session["filters"] = store
    session.modified = True
    return f


def period_range(f):
    """(début, fin) au format AAAA-MM-JJ de la période choisie ; (None, None) = toute période."""
    per = f.get("per") or ""
    try:
        if per == "annee":
            y = int(f["year"]); return "%d-01-01" % y, "%d-12-31" % y
        if per == "trimestre":
            y, qn = int(f["year"]), int(f["quarter"])
            start = dt.date(y, 3 * qn - 2, 1)
            return start.isoformat(), (add_months(start, 3) - dt.timedelta(days=1)).isoformat()
        if per == "mois":
            start = dt.date.fromisoformat(f["month"] + "-01")
            return start.isoformat(), (add_months(start, 1) - dt.timedelta(days=1)).isoformat()
        if per == "jour":
            d = dt.date.fromisoformat(f["day"]); return d.isoformat(), d.isoformat()
        if per == "plage":
            a = f.get("dfrom") or None
            b = f.get("dto") or None
            for v in (a, b):
                if v:
                    dt.date.fromisoformat(v)
            if a and b and a > b:
                a, b = b, a
            return a, b
    except (ValueError, KeyError, TypeError):
        pass
    return None, None


def period_sql(col, f):
    """Clause SQL « col dans la période » (col au format date ou date-heure)."""
    a, b = period_range(f)
    sql, args = "", []
    if a:
        sql += " AND substr(%s,1,10)>=?" % col; args.append(a)
    if b:
        sql += " AND substr(%s,1,10)<=?" % col; args.append(b)
    return sql, args


def period_label(f):
    a, b = period_range(f)
    if not a and not b:
        return ""
    fmt = lambda v: dt.date.fromisoformat(v).strftime("%d/%m/%Y") if v else "…"
    return fmt(a) if a == b else "%s → %s" % (fmt(a), fmt(b))


app.jinja_env.globals.update(PERIOD_KINDS=PERIOD_KINDS, period_label=period_label, today=today,
                             ANOMALY_FORCED_TYPE=ANOMALY_FORCED_TYPE, ANOMALY_EXAMPLES=ANOMALY_EXAMPLES)


def filter_people(rows, f):
    """Personnes des filtres : seulement celles de l'usine / ligne / SGA choisie."""
    plant, line, sga = str(f.get("plant") or ""), str(f.get("line") or ""), str(f.get("sga") or "")
    if not (plant or line or sga):
        return rows
    if sga:
        keep = {r["user_id"] for r in q("SELECT user_id FROM user_sga WHERE sga_id=?", (sga,))}
    elif line:
        keep = {r["user_id"] for r in q("SELECT us.user_id FROM user_sga us JOIN sga s ON s.id=us.sga_id WHERE s.line_id=? "
                                        "UNION SELECT user_id FROM user_lines WHERE line_id=?", (line, line))}
    else:
        keep = {r["user_id"] for r in q("SELECT user_id FROM user_plants WHERE plant_id=?", (plant,))}
    return [r for r in rows if r["id"] in keep]


def scoped_equipment():
    clause, args = data_scope("e.line_id", "e.sga_id")
    return q("SELECT e.*, s.name sga_name, l.name line_name, l.plant_id, p.name plant_name FROM equipment e LEFT JOIN sga s ON s.id=e.sga_id "
             "JOIN lines l ON l.id=e.line_id JOIN plants p ON p.id=l.plant_id WHERE " + clause +
             " ORDER BY p.name, l.name, e.position, e.name", args)


def team_members(u=None, sga_id=None):
    """Membres suivis : pour un chef d'équipe, les opérateurs / techniciens rattachés à lui ; pour un leader SGA, sa SGA."""
    u = u or g.user
    if u["role"] in CHEF_ROLES:
        sql = "SELECT DISTINCT m.* FROM users m WHERE m.active=1 AND m.supervisor_id=?"
        args = [u["id"]]
        if sga_id:
            sql += " AND m.id IN (SELECT user_id FROM user_sga WHERE sga_id=?)"
            args.append(int(sga_id))
        return q(sql + " ORDER BY m.role, m.name", args)
    ids = scope_sga_ids(u)
    if sga_id:
        ids = [int(sga_id)] if ids is None or int(sga_id) in ids else []
    clause, args = in_clause("us.sga_id", ids)
    roles = FIELD_ROLES
    if u["role"] == "Chef d'équipe Production":
        roles = ("Opérateur",)
    elif u["role"] == "Chef d'équipe Maintenance":
        roles = ("Technicien",)
    return q("SELECT DISTINCT us_u.* FROM users us_u JOIN user_sga us ON us.user_id=us_u.id WHERE us_u.active=1 AND " + clause +
             " AND us_u.role IN (%s) ORDER BY us_u.role, us_u.name" % ",".join("?" * len(roles)), args + list(roles))


def can_act_on_tag(tag):
    line_id = tag["eq_line_id"] if "eq_line_id" in tag.keys() else tag["line_id"]
    if not line_allowed(line_id):
        return False
    if can("tags_all"):
        return True
    if not can("tags_move"):
        return False
    return in_data_scope(line_id, tag["sga_id"])


def user_sga_names(user_id):
    return ", ".join(r["name"] for r in q("SELECT s.name FROM sga s JOIN user_sga us ON us.sga_id=s.id WHERE us.user_id=? ORDER BY s.name", (user_id,)))


@app.context_processor
def inject():
    ctx = dict(can=can, is_admin=is_admin, me=g.get("user"), storage_warning=storage_warning(), TAG_TYPES=TAG_TYPES, TAG_TYPE=TAG_TYPE, STATUSES=STATUSES,
               STATUS_INFO=STATUS_INFO, ANOMALY_TYPES=ANOMALY_TYPES, FREQUENCIES=FREQUENCIES, MACHINE_STATES=MACHINE_STATES,
               DOC_TYPES=DOC_TYPES, ROLES=ROLES, PERMS=PERMS, PDR_COLORS=PDR_COLORS, today_str=today().strftime("%d/%m/%Y"), today_iso=today().isoformat(),
               CIL_TYPES=CIL_TYPES, CIL=CIL)
    if g.get("user"):
        ctx["me_sgas"] = user_sga_names(g.user["id"])
        if can("checklists_manage"):
            cc, ca = data_scope("e.line_id", "e.sga_id")
            ctx["nav_cm"] = q("SELECT COUNT(*) n FROM countermeasures m JOIN equipment e ON e.id=m.equipment_id "
                              "WHERE m.status='À intégrer' AND " + cc, ca, one=True)["n"]
        else:
            ctx["nav_cm"] = 0
        ctx["me_plants"] = ", ".join(p["name"] for p in scoped_plants()) if not is_global() else "Toutes les usines"
        ctx["nav_tasks"] = q("SELECT COUNT(*) n FROM tasks WHERE assigned_to=? AND status IN ('À réaliser','En cours') AND due_date<='" + today().isoformat() + "'",
                             (g.user["id"],), one=True)["n"]
    ctx["LANGS"] = i18n.LANGS
    ctx["cur_lang"] = current_lang()
    ctx["js_i18n"] = i18n.js_dict(ctx["cur_lang"])
    return ctx


# ---------------------------------------------------------------------------
# Langue de l'interface (français, anglais, portugais) — les saisies des utilisateurs ne sont jamais traduites
# ---------------------------------------------------------------------------
i18n.ENUM.update(ROLES + STATUSES + list(TASK_OPEN) + list(TASK_DONE) + ANOMALY_TYPES + FREQUENCIES + MACHINE_STATES
                 + [d[0] for d in DOC_TYPES] + [c[0] for c in CIL_TYPES] + [t["key"] for t in TAG_TYPES]
                 + ["À intégrer", "Intégrée", "Intégrée CIL", "Intégrée PMP", "Réalisée", "Sensibilisée", "Demandée", "Validée", "Commandée", "Réceptionnée", "Refusée", "Self"])
_LANG_ENVS = {}
app.jinja_env.filters["t"] = lambda v: i18n.tr(v, current_lang()) if isinstance(v, str) else v


def current_lang():
    if "lang_cache" in g:
        return g.lang_cache
    lang = None
    u = g.get("user")
    if u is not None and "lang" in u.keys():
        lang = u["lang"]
    lang = lang if lang in i18n.LANG_CODES else session.get("lang")
    g.lang_cache = lang if lang in i18n.LANG_CODES else i18n.DEFAULT
    return g.lang_cache


def _lang_env(lang):
    env = _LANG_ENVS.get(lang)
    if env is None:
        env = app.jinja_env.overlay(loader=i18n.TranslatingLoader(app.jinja_env.loader, lang), cache_size=400)
        _LANG_ENVS[lang] = env
    return env


def render_template(template_name_or_list, **context):
    lang = current_lang()
    if lang == i18n.DEFAULT:
        return _flask_render_template(template_name_or_list, **context)
    tpl = _lang_env(lang).get_or_select_template(template_name_or_list)
    return _flask_render(app, tpl, context)


@app.route("/langue/<code>")
def set_lang(code):
    if code in i18n.LANG_CODES:
        session["lang"] = code
        if g.get("user") is not None:
            ex("UPDATE users SET lang=? WHERE id=?", (code, g.user["id"]))
    nxt = request.referrer or url_for("home")
    return redirect(nxt if nxt.startswith(request.host_url) or nxt.startswith("/") else url_for("home"))


@app.after_request
def translate_response(resp):
    try:
        lang = current_lang() if g.get("user") is not None or "lang" in session else i18n.DEFAULT
    except RuntimeError:
        return resp
    if lang == i18n.DEFAULT or resp.direct_passthrough or resp.status_code in (301, 302, 303, 304, 307, 308):
        return resp
    if resp.mimetype == "text/html":
        resp.set_data(i18n.translate_html(resp.get_data(as_text=True), lang))
    elif resp.mimetype == "application/json":
        try:
            data = json.loads(resp.get_data(as_text=True))
        except ValueError:
            return resp
        resp.set_data(json.dumps(i18n.translate_json(data, lang), ensure_ascii=False))
    return resp


@app.errorhandler(403)
def forbidden(e):
    return render_template("message.html", title="Accès refusé",
                           message="Votre profil n'a pas accès à cette page. Contactez l'administrateur pour obtenir le droit."), 403


@app.errorhandler(404)
def not_found(e):
    return render_template("message.html", title="Page introuvable", message="L'élément demandé n'existe pas."), 404


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = q("SELECT * FROM users WHERE username=? AND active=1", (request.form.get("username", "").strip(),), one=True)
        if u and check_password_hash(u["password_hash"], request.form.get("password", "")):
            session.clear()
            session.permanent = True
            session["uid"] = u["id"]
            if u["must_change_password"]:
                flash("Première connexion : choisissez votre mot de passe personnel pour continuer.", "error")
                return redirect(url_for("account"))
            nxt = request.args.get("next") or url_for("home")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith(("//", "/\\")) else url_for("home"))
        flash("Identifiant ou mot de passe incorrect.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    lang = current_lang()
    session.clear()
    if lang != i18n.DEFAULT:
        session["lang"] = lang
    return redirect(url_for("login"))


# ---------------------------------------------------------------------------
# Indicateurs
# ---------------------------------------------------------------------------
def pct(a, b):
    return round(100 * a / b) if b else 0


def week_bounds(d=None):
    d = d or today()
    start = d - dt.timedelta(days=d.weekday())
    return start, start + dt.timedelta(days=6)


def period_since(key):
    T = today()
    return {"semaine": week_bounds()[0], "mois": T - dt.timedelta(days=30), "trimestre": T - dt.timedelta(days=90)}.get(key)


def user_kpis(user_id, since=None, until=None):
    since = since or week_bounds()[0]
    until = min(until or today(), today())
    rows = q("SELECT status FROM tasks WHERE assigned_to=? AND due_date>=? AND due_date<=?", (user_id, since.isoformat(), until.isoformat()))
    planned = len(rows)
    done = sum(1 for r in rows if r["status"] in TASK_DONE)
    open_tags = q("SELECT COUNT(*) n FROM tags WHERE (treated_by=? OR (observed_by=? AND treated_by IS NULL)) AND status IN ('Nouveau','En cours')",
                  (user_id, user_id), one=True)["n"]
    emitted = q("SELECT COUNT(*) n FROM tags WHERE observed_by=? AND substr(created_at,1,10)>=? AND substr(created_at,1,10)<=?",
                (user_id, since.isoformat(), (until or today()).isoformat()), one=True)["n"]
    s5 = q("SELECT b.score_5s FROM sga_board b JOIN user_sga us ON us.sga_id=b.sga_id WHERE us.user_id=? LIMIT 1", (user_id,), one=True)
    return {"planned": planned, "done": done, "rate": pct(done, planned), "open_tags": open_tags, "emitted": emitted,
            "score_5s": s5["score_5s"] if s5 and s5["score_5s"] is not None else None}


def dashboard_data(f):
    """f : dict de filtres (plant, line, sga, chef, user, period)."""
    T = today()
    p_from, p_to = period_range(f)
    since = dt.date.fromisoformat(p_from) if p_from else None
    until = min(dt.date.fromisoformat(p_to), T) if p_to else T
    clauses_t, args_t = [], []
    clauses_k, args_k = [], []
    sc, sa = data_scope("e.line_id", "t.sga_id")
    clauses_t.append(sc); args_t += sa
    sc, sa = data_scope("e.line_id", "e.sga_id")
    clauses_k.append(sc); args_k += sa
    for col, key in (("l.plant_id", "plant"), ("e.line_id", "line"), ("e.sga_id", "sga")):
        if f.get(key):
            clauses_t.append(col + "=?"); args_t.append(f[key])
            clauses_k.append(col + "=?"); args_k.append(f[key])
    users = None
    if f.get("user"):
        users = [int(f["user"])]
    elif f.get("chef"):
        uc, ua = users_scope("id")
        chef = q("SELECT * FROM users WHERE id=? AND " + uc, [f["chef"]] + ua, one=True)
        users = [m["id"] for m in team_members(chef)] if chef else []
    if users is not None:
        c1, a1 = in_clause("t.observed_by", users)
        c2, a2 = in_clause("t.treated_by", users)
        clauses_t.append("(%s OR %s)" % (c1, c2)); args_t += a1 + a2
        c3, a3 = in_clause("k.assigned_to", users)
        clauses_k.append(c3); args_k += a3
    base_t = " FROM tags t JOIN equipment e ON e.id=t.equipment_id JOIN lines l ON l.id=e.line_id WHERE " + " AND ".join(clauses_t)
    base_k = (" FROM tasks k JOIN checklists c ON c.id=k.checklist_id JOIN equipment e ON e.id=c.equipment_id "
              "JOIN lines l ON l.id=e.line_id WHERE " + " AND ".join(clauses_k))
    per_t, per_ta = period_sql("COALESCE(t.observed_at, t.created_at)", f)
    per_k, per_ka = " AND k.due_date<=?", [until.isoformat()]
    if since:
        per_k += " AND k.due_date>=?"; per_ka.append(since.isoformat())
    tags = q("SELECT t.*, e.name eq_name" + base_t + per_t, args_t + per_ta)
    tasks = q("SELECT k.status, k.duration_min, c.duration_min std" + base_k + per_k, args_k + per_ka)
    total = len(tags)
    treated = sum(1 for t in tags if t["status"] in ("Traité", "Contre-mesure"))
    by_type = [{"t": tt, "n": sum(1 for t in tags if t["type"] == tt["key"]),
                "treated": sum(1 for t in tags if t["type"] == tt["key"] and t["status"] in ("Traité", "Contre-mesure"))} for tt in TAG_TYPES]
    by_status = [{"s": s, "n": sum(1 for t in tags if t["status"] == s)} for s in STATUSES]
    by_anomaly = sorted([{"a": a, "n": sum(1 for t in tags if t["anomaly_type"] == a)} for a in ANOMALY_TYPES], key=lambda x: -x["n"])
    planned = len(tasks)
    done = sum(1 for k in tasks if k["status"] in TASK_DONE)
    to_confirm = sum(1 for k in tasks if k["status"] == "Réalisée") + sum(
        1 for t in tags if t["status"] in ("Traité", "Contre-mesure") and not t["confirmed_at"])
    # Transfert RCM -> AM
    tr_clause, tr_args = data_scope("e.line_id", "e.sga_id")
    extra, extra_a = "", []
    for col, key in (("l.plant_id", "plant"), ("e.line_id", "line"), ("e.sga_id", "sga")):
        if f.get(key):
            extra += " AND %s=?" % col; extra_a.append(f[key])
    tr = q("SELECT SUM(c.transferred) tr, SUM(CASE WHEN c.activity_type='RCM' THEN 1 ELSE 0 END) rcm FROM checklists c "
           "JOIN equipment e ON e.id=c.equipment_id JOIN lines l ON l.id=e.line_id WHERE c.active=1 AND " + tr_clause + extra,
           tr_args + extra_a, one=True)
    transfer = pct(tr["tr"] or 0, (tr["tr"] or 0) + (tr["rcm"] or 0))
    # Audits
    au_clause, au_args = data_scope("s.line_id", "a.sga_id")
    au = q("SELECT AVG(a.score) s FROM audits a JOIN sga s ON s.id=a.sga_id JOIN lines l ON l.id=s.line_id WHERE " + au_clause +
           (" AND l.plant_id=?" if f.get("plant") else "") + (" AND s.line_id=?" if f.get("line") else "") +
           (" AND a.sga_id=?" if f.get("sga") else ""),
           au_args + [x for x in (f.get("plant"), f.get("line"), f.get("sga")) if x], one=True)
    # SGA ranking
    sga_rows = []
    for s in scoped_sgas():
        if f.get("sga") and str(s["id"]) != str(f["sga"]):
            continue
        if f.get("line") and str(s["line_id"]) != str(f["line"]):
            continue
        if f.get("plant") and str(s["plant_id"]) != str(f["plant"]):
            continue
        st = [t for t in tags if t["sga_id"] == s["id"]]
        tk = q("SELECT k.status FROM tasks k JOIN checklists c ON c.id=k.checklist_id JOIN equipment e ON e.id=c.equipment_id "
               "WHERE e.sga_id=? AND k.due_date<=?" + (" AND k.due_date>=?" if since else ""),
               [s["id"], until.isoformat()] + ([since.isoformat()] if since else []))
        last_audit = q("SELECT score, level FROM audits WHERE sga_id=? ORDER BY audit_date DESC, id DESC LIMIT 1", (s["id"],), one=True)
        sga_rows.append({"s": s, "open": sum(1 for t in st if t["status"] in ("Nouveau", "En cours")), "total": len(st),
                         "rate": pct(sum(1 for k in tk if k["status"] in TASK_DONE), len(tk)),
                         "audit": last_audit})
    # Tendance 8 semaines
    trend = []
    ws, _ = week_bounds()
    for i in range(7, -1, -1):
        a = ws - dt.timedelta(weeks=i)
        b = a + dt.timedelta(days=7)
        created = q("SELECT COUNT(*) n" + base_t + " AND t.created_at>=? AND t.created_at<?", args_t + [a.isoformat(), b.isoformat()], one=True)["n"]
        resolved = q("SELECT COUNT(*) n" + base_t + " AND t.resolved_at>=? AND t.resolved_at<?", args_t + [a.isoformat(), b.isoformat()], one=True)["n"]
        trend.append({"label": a.strftime("%d/%m"), "created": created, "resolved": resolved})
    return {"total": total, "treated": treated, "treat_rate": pct(treated, total), "by_type": by_type, "by_status": by_status,
            "by_anomaly": by_anomaly, "planned": planned, "done": done, "real_rate": pct(done, planned),
            "to_confirm": to_confirm, "transfer": transfer, "audit_avg": round(au["s"]) if au and au["s"] else None,
            "sga_rows": sga_rows, "trend": trend, "trend_max": max([1] + [max(x["created"], x["resolved"]) for x in trend]),
            "open": sum(1 for t in tags if t["status"] in ("Nouveau", "En cours"))}


# ---------------------------------------------------------------------------
# Accueil
# ---------------------------------------------------------------------------
@app.route("/")
def home():
    u = g.user
    if u["role"] in FIELD_ROLES:
        return home_field()
    if u["role"] in TEAM_ROLES:
        return home_team()
    return dashboard(home=True)


def task_rows(where, args):
    return q("""SELECT k.*, c.name cl_name, COALESCE((SELECT SUM(ti.duration_min) FROM task_items ti WHERE ti.task_id=k.id), c.duration_min) std,
               COALESCE((SELECT GROUP_CONCAT(DISTINCT ti.organe) FROM task_items ti WHERE ti.task_id=k.id AND ti.organe!=''), c.organe) organe,
               COALESCE((SELECT GROUP_CONCAT(DISTINCT ti.frequency) FROM task_items ti WHERE ti.task_id=k.id), c.frequency) frequency, e.name eq_name, u.name user_name,
               (SELECT COUNT(*) FROM task_items i WHERE i.task_id=k.id) n_items,
               (SELECT COUNT(*) FROM task_items i WHERE i.task_id=k.id AND i.ok IS NOT NULL) n_done
               FROM tasks k JOIN checklists c ON c.id=k.checklist_id JOIN equipment e ON e.id=c.equipment_id
               LEFT JOIN users u ON u.id=k.assigned_to WHERE """ + where, args)


def home_field():
    u = g.user
    k = user_kpis(u["id"])
    tasks = task_rows("k.assigned_to=? AND k.due_date<=? AND (k.status IN ('À réaliser','En cours') OR k.due_date>=?) ORDER BY "
                      "CASE k.status WHEN 'En cours' THEN 0 WHEN 'À réaliser' THEN 1 ELSE 2 END, k.due_date LIMIT 12",
                      (u["id"], today().isoformat(), week_bounds()[0].isoformat()))
    clause, args = data_scope("e.line_id", "t.sga_id")
    tags = q("SELECT t.*, e.name eq_name FROM tags t JOIN equipment e ON e.id=t.equipment_id WHERE " + clause +
             " AND (t.observed_by=? OR t.treated_by=? OR t.status IN ('Nouveau','En cours')) ORDER BY t.created_at DESC LIMIT 6",
             args + [u["id"], u["id"]])
    dc, da = data_scope("e.line_id", "e.sga_id")
    docs = q("SELECT d.*, e.name eq_name FROM documents d JOIN equipment e ON e.id=d.equipment_id WHERE " + dc +
             " ORDER BY d.doc_type, d.title LIMIT 6", da)
    return render_template("home_field.html", k=k, tasks=tasks, tags=tags, docs=docs)


def home_team():
    u = g.user
    f = page_filters(("sga", "member") + PERIOD_KEYS, defaults={"per": "mois"})
    sga_id, member_id = f["sga"], f["member"]
    p_from, p_to = period_range(f)
    since = dt.date.fromisoformat(p_from) if p_from else dt.date(2000, 1, 1)
    until = dt.date.fromisoformat(p_to) if p_to else today()
    members = team_members(u, sga_id or None)
    member_ids = [m["id"] for m in members]
    shown = [m for m in members if not member_id or str(m["id"]) == member_id]
    perf = []
    for m in shown:
        k = user_kpis(m["id"], since, until)
        perf.append({"m": m, "k": k, "sga": user_sga_names(m["id"])})
    ids = scope_sga_ids()
    if sga_id:
        ids = [int(sga_id)] if _int(sga_id) is not None and (ids is None or int(sga_id) in ids) else []
    clause, args = in_clause("t.sga_id", ids)
    tags = q("SELECT t.status, t.confirmed_at FROM tags t WHERE " + clause + " AND substr(t.created_at,1,10)>=? AND substr(t.created_at,1,10)<=?",
             args + [since.isoformat(), until.isoformat()])
    to_confirm_tasks, to_confirm_tags = [], []
    if can("confirm") and member_ids:
        mc, ma = in_clause("k.assigned_to", member_ids)
        to_confirm_tasks = task_rows(mc + " AND k.status='Réalisée' ORDER BY k.completed_at DESC", ma)
        tc, ta = in_clause("t.treated_by", member_ids)
        to_confirm_tags = q("SELECT t.*, e.name eq_name, u.name user_name FROM tags t JOIN equipment e ON e.id=t.equipment_id "
                            "LEFT JOIN users u ON u.id=t.treated_by WHERE " + tc +
                            " AND t.status IN ('Traité','Contre-mesure') AND t.confirmed_at IS NULL ORDER BY t.resolved_at DESC", ta)
    planned = sum(p["k"]["planned"] for p in perf)
    done = sum(p["k"]["done"] for p in perf)
    kpi = {"tags": len(tags), "open": sum(1 for t in tags if t["status"] == "En cours"),
           "new": sum(1 for t in tags if t["status"] == "Nouveau"),
           "to_confirm": len(to_confirm_tasks) + len(to_confirm_tags),
           "treated": sum(1 for t in tags if t["status"] in ("Traité", "Contre-mesure")), "rate": pct(done, planned)}
    my_tasks = task_rows("k.assigned_to=? AND k.status IN ('À réaliser','En cours') ORDER BY k.due_date", (u["id"],))
    to_validate = SAP["pending_validation"](u) if can("tag_validate") else []
    return render_template("home_team.html", to_validate=to_validate, sap_linked=SAP["has_token"](u["id"]), perf=perf, kpi=kpi, members=members, sgas=scoped_sgas(), sel_sga=sga_id,
                           sel_member=member_id, f=f, to_confirm_tasks=to_confirm_tasks,
                           to_confirm_tags=to_confirm_tags, my_tasks=my_tasks)


@app.route("/dashboard")
def dashboard(home=False):
    if not home and not (can("dashboard_global") or g.user["role"] in TEAM_ROLES):
        abort(403)
    f = page_filters(("plant", "line", "sga", "chef", "user") + PERIOD_KEYS, defaults={"per": "mois"})
    data = dashboard_data(f)
    sc, sa = in_clause("us.sga_id", scope_sga_ids())
    users = q("SELECT DISTINCT u.* FROM users u JOIN user_sga us ON us.user_id=u.id WHERE u.active=1 AND " + sc +
              " AND u.role IN ('Opérateur','Technicien') ORDER BY u.name", sa)
    uc, ua = users_scope("id")
    chefs = q("SELECT * FROM users WHERE active=1 AND role IN (?,?,?) AND " + uc + " ORDER BY name", list(TEAM_ROLES) + ua)
    opts = filter_options(f)
    opts.pop("equipment")
    to_validate = SAP["pending_validation"](g.user) if (home and can("tag_validate")) else []
    return render_template("dashboard.html", to_validate=to_validate, d=data, f=f, users=filter_people(users, f),
                           chefs=filter_people(chefs, f), is_home=home, **opts)


# ---------------------------------------------------------------------------
# Tableau de bord de suivi AM (accès donné par l'administrateur)
# ---------------------------------------------------------------------------
TBD_SGA_METRICS = [
    ("principes_etablis", "Principes de fonctionnement établis par les opérateurs"),
    ("principes_objectif", "Objectif : principes de fonctionnement"),
]
TBD_MONTHS = ["Janv.", "Févr.", "Mars", "Avr.", "Mai", "Juin", "Juil.", "Août", "Sept.", "Oct.", "Nov.", "Déc."]
TBD_COLORS = ["#1687e8", "#d71920", "#17a45a", "#f08a00", "#6b4fd8", "#0d1f4f", "#00a3a3", "#b5179e", "#7a8b00", "#8a4b00"]
SOC_TYPE, HTR_TYPE = SOC_HTR_TYPES


def tbd_month(s):
    try:
        y, m = (int(x) for x in (s or "").split("-")[:2])
        return dt.date(y, m, 1)
    except (ValueError, TypeError):
        d = today()
        return dt.date(d.year, d.month, 1)


def tbd_month_end(m0):
    return (m0.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)


def tbd_week_key(d):
    y, w, _ = d.isocalendar()
    return "%d-W%02d" % (y, w)


def tbd_rate(a, b):
    return round(100.0 * a / b) if b else None


def tbd_num(v):
    if v is None:
        return ""
    return ("%.2f" % v).rstrip("0").rstrip(".")


def tbd_svg(labels, series, unit="", pct=False, height=230):
    """Courbes simples en SVG : series = [(nom, couleur, [valeurs ou None], épais)]."""
    W, H, L, R, T, B = 900, height, 46, 12, 12, 28
    vals = [v for _, _, vs, _ in series for v in vs if v is not None]
    top = 100.0
    if not pct:
        raw = max(vals) if vals and max(vals) > 0 else 1.0
        mag = 10 ** math.floor(math.log10(raw))
        top = next(m * mag for m in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10) if m * mag >= raw)
    n = max(len(labels), 2)
    X = lambda i: L + (W - L - R) * i / (n - 1)
    Y = lambda v: T + (H - T - B) * (1 - min(v, top) / top)
    lang = current_lang()
    labels = [i18n.tr(lab, lang) for lab in labels]
    out = ['<svg viewBox="0 0 %d %d" class="tbd-svg" role="img">' % (W, H)]
    for k in range(5):
        v = top * k / 4
        y = Y(v)
        out.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="#e6eaee"/>' % (L, W - R, y, y))
        out.append('<text x="%d" y="%.1f" text-anchor="end" font-size="11" fill="#6b7480">%s%s</text>'
                   % (L - 6, y + 4, tbd_num(round(v, 2)), "%" if pct else ""))
    step = max(1, len(labels) // 13 + (1 if len(labels) % 13 else 0)) if len(labels) > 13 else 1
    for i, lab in enumerate(labels):
        if i % step == 0:
            out.append('<text x="%.1f" y="%d" text-anchor="middle" font-size="11" fill="#6b7480">%s</text>' % (X(i), H - 8, escape(lab)))
    for name, color, vs, bold in series:
        seg = []
        for i, v in enumerate(vs + [None]):
            if v is not None:
                seg.append((X(i), Y(v), v))
            elif seg:
                if len(seg) > 1:
                    out.append('<polyline fill="none" stroke="%s" stroke-width="%s" points="%s"/>'
                               % (color, 3 if bold else 2, " ".join("%.1f,%.1f" % (x, y) for x, y, _ in seg)))
                seg = []
        for i, v in enumerate(vs):
            if v is not None:
                out.append('<circle cx="%.1f" cy="%.1f" r="%s" fill="%s"><title>%s · %s : %s%s</title></circle>'
                           % (X(i), Y(v), 4 if bold else 3, color, escape(name), escape(labels[i]), tbd_num(v), unit))
    out.append("</svg>")
    return Markup("".join(out))


def tbd_latest(metric, sga_ids, until, since="0000-00"):
    total = None
    for sid in sga_ids:
        r = q("SELECT value FROM tbd_values WHERE metric=? AND sga_id=? AND equipment_id=0 AND period<=? AND period>=? "
              "AND value IS NOT NULL ORDER BY period DESC LIMIT 1", (metric, sid, until, since), one=True)
        if r:
            total = (total or 0) + r["value"]
    return total


def tbd_ci_auto(eq_ids, year=None, weeks=None):
    """Temps réel des tâches CILT contenant au moins un point C ou I, en heures, par machine et semaine ISO."""
    out = {}
    if not eq_ids:
        return out
    ec, ea = in_clause("c.equipment_id", eq_ids)
    rows = q("""SELECT c.equipment_id eq, COALESCE(k.completed_at, k.due_date) d, k.duration_min FROM tasks k
                JOIN checklists c ON c.id=k.checklist_id WHERE """ + ec + """ AND k.status IN ('Réalisée','Confirmée')
                AND k.duration_min IS NOT NULL AND EXISTS(SELECT 1 FROM task_items ti WHERE ti.task_id=k.id AND ti.cil_type IN ('C','I'))""", ea)
    for r in rows:
        try:
            d = dt.date.fromisoformat((r["d"] or "")[:10])
        except ValueError:
            continue
        key = tbd_week_key(d)
        if (year and not key.startswith("%d-" % year)) or (weeks and key not in weeks):
            continue
        out[(r["eq"], key)] = out.get((r["eq"], key), 0) + r["duration_min"] / 60.0
    return out


def tbd_filters():
    f = page_filters(("plant", "line", "sga", "month"))
    m0 = tbd_month(f["month"])
    f["month"] = m0.strftime("%Y-%m")
    opts = filter_options(f)
    sgas = [s for s in opts["sgas"] if not f["sga"] or str(s["id"]) == f["sga"]]
    if f["sga"] and not sgas:
        f["sga"] = ""
        opts = filter_options(f)
        sgas = opts["sgas"]
    return f, m0, opts, sgas


def tbd_data(f, m0, opts, sgas):
    year, cur = m0.year, m0.strftime("%Y-%m")
    first = "%d-01" % year
    n_months = m0.month
    months = ["%d-%02d" % (year, i) for i in range(1, 13)]
    equipment = opts["equipment"]
    eq_ids = [e["id"] for e in equipment]
    sga_ids = [s["id"] for s in sgas]
    ec, ea = in_clause("t.equipment_id", eq_ids)
    tags = q("SELECT t.type, t.status, t.anomaly_type, substr(t.created_at,1,7) cm, substr(t.resolved_at,1,7) rm, "
             "(SELECT 1 FROM sga s WHERE s.id=t.sga_id) on_board FROM tags t WHERE "
             + ec + " AND (substr(t.created_at,1,4)=? OR substr(t.resolved_at,1,4)=?)", ea + [str(year), str(year)])
    ident = {t["key"]: [0] * 12 for t in TAG_TYPES}
    treat = {t["key"]: [0] * 12 for t in TAG_TYPES}
    soc = htr = soc_carto = htr_carto = 0
    for t in tags:
        if t["type"] not in ident:
            continue
        if t["cm"] and t["cm"][:4] == str(year):
            ident[t["type"]][int(t["cm"][5:7]) - 1] += 1
            if t["cm"] <= cur:
                soc += t["anomaly_type"] == SOC_TYPE
                htr += t["anomaly_type"] == HTR_TYPE
                soc_carto += t["anomaly_type"] == SOC_TYPE and bool(t["on_board"])
                htr_carto += t["anomaly_type"] == HTR_TYPE and bool(t["on_board"])
        if t["status"] in ("Traité", "Contre-mesure") and t["rm"] and t["rm"][:4] == str(year):
            treat[t["type"]][int(t["rm"][5:7]) - 1] += 1
    cum = {}
    for k in ident:
        cum[k] = [tbd_rate(sum(treat[k][:i + 1]), sum(ident[k][:i + 1])) if i < n_months else None for i in range(12)]
    tot_ident = sum(sum(v[:n_months]) for v in ident.values())
    tot_treat = sum(sum(v[:n_months]) for v in treat.values())
    am_treat = sum(treat["AM"][:n_months])

    # checklists : points C / I définis, exécutés et conformes (tâches échues de l'année jusqu'au mois choisi)
    cc, ca = in_clause("c.equipment_id", eq_ids)
    defined = {r["cil_type"]: r["n"] for r in q("SELECT ci.cil_type, COUNT(*) n FROM checklist_items ci JOIN checklists c ON c.id=ci.checklist_id "
                                                 "WHERE c.active=1 AND ci.cil_type IN ('C','I') AND " + cc + " GROUP BY ci.cil_type", ca)}
    last_day = min(tbd_month_end(m0), today()).isoformat()
    exe = {r["cil_type"]: r for r in q("""SELECT ti.cil_type, COUNT(*) planned,
            SUM(CASE WHEN ti.ok IS NOT NULL AND k.status IN ('Réalisée','Confirmée') THEN 1 ELSE 0 END) executed,
            SUM(CASE WHEN ti.ok=1 AND k.status IN ('Réalisée','Confirmée') THEN 1 ELSE 0 END) conform
            FROM task_items ti JOIN tasks k ON k.id=ti.task_id JOIN checklists c ON c.id=k.checklist_id
            WHERE ti.cil_type IN ('C','I') AND """ + cc + " AND k.due_date>=? AND k.due_date<=? GROUP BY ti.cil_type",
                                         ca + ["%d-01-01" % year, last_day])}
    cil = {}
    for k in ("C", "I"):
        r = exe.get(k)
        p, e_, c_ = (r["planned"], r["executed"] or 0, r["conform"] or 0) if r else (0, 0, 0)
        cil[k] = {"planned": p, "executed": e_, "conform": c_, "exec_rate": tbd_rate(e_, p), "conf_rate": tbd_rate(c_, e_)}

    # saisies manuelles
    principes = tbd_latest("principes_etablis", sga_ids, cur)
    objectif = tbd_latest("principes_objectif", sga_ids, cur)

    # MTBF par machine et par mois (saisie)
    vc, va = in_clause("equipment_id", eq_ids)
    mt = {}
    for r in q("SELECT equipment_id, period, value FROM tbd_values WHERE metric='mtbf' AND " + vc + " AND period>=? AND period<=?",
               va + [first, cur]):
        mt.setdefault(r["equipment_id"], [None] * 12)[int(r["period"][5:7]) - 1] = r["value"]
    eq_name = {e["id"]: e["name"] for e in equipment}
    mtbf_rows = [{"eq": eq_name[i], "vals": v[:n_months]} for i, v in sorted(mt.items(), key=lambda kv: eq_name.get(kv[0], ""))
                 if i in eq_name]

    # temps C.I par machine et par semaine (plateforme, remplacé par la saisie s'il y en a une)
    week_end = tbd_week_key(tbd_month_end(m0))
    n_weeks = int(week_end[-2:]) if week_end.startswith(str(year)) else 52
    weeks = ["%d-W%02d" % (year, i) for i in range(1, n_weeks + 1)]
    ci = {(k[0], k[1]): (v, "auto") for k, v in tbd_ci_auto(eq_ids, year).items() if k[1] in weeks}
    for r in q("SELECT equipment_id, period, value FROM tbd_values WHERE metric='ci_time' AND " + vc + " AND period>=? AND period<=?",
               va + [weeks[0], weeks[-1]]):
        if r["value"] is not None:
            ci[(r["equipment_id"], r["period"])] = (r["value"], "man")
    ci_eq = sorted({k[0] for k in ci if k[0] in eq_name}, key=lambda i: eq_name[i])
    ci_rows = [{"eq": eq_name[i], "vals": [ci.get((i, w)) for w in weeks]} for i in ci_eq]
    ci_total = [round(sum(ci[(i, w)][0] for i in ci_eq if (i, w) in ci), 2) if any((i, w) in ci for i in ci_eq) else None for w in weeks]

    week_labels = ["S%d" % int(w[-2:]) for w in weeks]
    charts = {
        "treat": tbd_svg(TBD_MONTHS, [("TAGs " + t["label"], t["color"] if t["key"] != "SAFETY" else "#d9a800",
                                       cum[t["key"]], False) for t in TAG_TYPES], pct=True),
        "mtbf": tbd_svg(TBD_MONTHS[:n_months], [(r["eq"], TBD_COLORS[i % len(TBD_COLORS)], r["vals"], False) for i, r in enumerate(mtbf_rows)],
                        unit=" h") if mtbf_rows else None,
        "ci": tbd_svg(week_labels, [(r["eq"], TBD_COLORS[i % len(TBD_COLORS)], [v[0] if v else None for v in r["vals"]], False)
                                    for i, r in enumerate(ci_rows)] + [("Total", "#17202b", ci_total, True)], unit=" h") if ci_rows else None,
    }
    sga_one = sgas[0] if f["sga"] and sgas else None
    return dict(year=year, cur=cur, n_months=n_months, months=months, ident=ident, treat=treat, cum=cum,
                tot_ident=tot_ident, tot_treat=tot_treat, am_treat=am_treat,
                treat_rate=tbd_rate(tot_treat, tot_ident), am_rate=tbd_rate(am_treat, tot_treat),
                ci_defined=defined.get("C", 0) + defined.get("I", 0), c_defined=defined.get("C", 0), i_defined=defined.get("I", 0),
                cil=cil, principes=principes, objectif=objectif, principes_rate=tbd_rate(principes or 0, objectif) if objectif else None,
                soc=soc, htr=htr, soc_carto=soc_carto, htr_carto=htr_carto,
                soc_rate=tbd_rate(soc_carto, soc), htr_rate=tbd_rate(htr_carto, htr),
                mtbf_rows=mtbf_rows, ci_rows=ci_rows, ci_total=ci_total, week_labels=week_labels, charts=charts,
                sga_one=sga_one, n_sgas=len(sgas))


@app.route("/suivi-am")
def tbd():
    if not (can("tbd_view") or can("tbd_edit")):
        abort(403)
    f, m0, opts, sgas = tbd_filters()
    d = tbd_data(f, m0, opts, sgas)
    opts.pop("equipment")
    return render_template("tbd.html", f=f, d=d, months_fr=TBD_MONTHS, tbd_num=tbd_num, **opts)


@app.route("/suivi-am/saisie", methods=["GET", "POST"])
@require("tbd_edit")
def tbd_input():
    src = request.form if request.method == "POST" else request.args
    f = {k: src.get(k, "") for k in ("plant", "line", "sga", "month")}
    m0 = tbd_month(f["month"])
    f["month"] = m0.strftime("%Y-%m")
    opts = filter_options(f)
    sga = next((s for s in opts["sgas"] if str(s["id"]) == f["sga"]), None)
    eqs = [e for e in opts["equipment"] if sga and e["sga_id"] == sga["id"]]
    days = [m0 + dt.timedelta(days=i) for i in range(tbd_month_end(m0).day)]
    weeks = []
    for d in days:
        k = tbd_week_key(d)
        if k not in weeks:
            weeks.append(k)
    period = f["month"]
    if request.method == "POST" and sga:
        n = 0

        def put(metric, eq_id, per, raw):
            raw = (raw or "").strip().replace(",", ".")
            old = q("SELECT value FROM tbd_values WHERE metric=? AND sga_id=? AND equipment_id=? AND period=?",
                    (metric, sga["id"], eq_id, per), one=True)
            if raw == "":
                if old:
                    ex("DELETE FROM tbd_values WHERE metric=? AND sga_id=? AND equipment_id=? AND period=?", (metric, sga["id"], eq_id, per))
                    return 1
                return 0
            try:
                v = float(raw)
            except ValueError:
                return 0
            if v < 0 or v > 1e6 or (old and old["value"] == v):
                return 0
            ex("""INSERT INTO tbd_values(metric,sga_id,equipment_id,period,value,updated_by,updated_at) VALUES(?,?,?,?,?,?,?)
                  ON CONFLICT(metric,sga_id,equipment_id,period) DO UPDATE SET value=excluded.value,
                  updated_by=excluded.updated_by, updated_at=excluded.updated_at""",
               (metric, sga["id"], eq_id, per, v, g.user["id"], now()))
            return 1
        for key, _ in TBD_SGA_METRICS:
            n += put(key, 0, period, request.form.get("sga__" + key))
        for e in eqs:
            n += put("mtbf", e["id"], period, request.form.get("mtbf__%d" % e["id"]))
            for w in weeks:
                n += put("ci_time", e["id"], w, request.form.get("ci__%d__%s" % (e["id"], w)))
        flash("%d valeur(s) enregistrée(s) pour %s · %s." % (n, sga["name"], i18n.tr(TBD_MONTHS[m0.month - 1], current_lang()) + " " + str(m0.year)), "success")
        return redirect(url_for("tbd_input", plant=f["plant"], line=f["line"], sga=f["sga"], month=f["month"]))
    vals = {}
    if sga:
        for r in q("SELECT metric, equipment_id, period, value FROM tbd_values WHERE sga_id=? AND (period=? OR period IN (%s))"
                   % ",".join("?" * len(weeks)), [sga["id"], period] + weeks):
            vals[(r["metric"], r["equipment_id"], r["period"])] = tbd_num(r["value"])
    auto = {k: round(v, 2) for k, v in tbd_ci_auto([e["id"] for e in eqs], weeks=set(weeks)).items()} if eqs else {}
    opts.pop("equipment")
    return render_template("tbd_input.html", f=f, sga=sga, eqs=eqs, weeks=weeks, vals=vals, auto=auto, period=period,
                           metrics=TBD_SGA_METRICS, month_label=i18n.tr(TBD_MONTHS[m0.month - 1], current_lang()) + " " + str(m0.year), tbd_num=tbd_num, **opts)


# ---------------------------------------------------------------------------
# Tâches (exécution des checklists)
# ---------------------------------------------------------------------------
@app.route("/tasks")
def my_tasks():
    u = g.user
    if can("tasks_simulate") and not request.args.get("reel") and (request.args.get("sim") or is_admin() or not can("tasks_exec")):
        return tasks_simulation()
    open_tasks = task_rows("k.assigned_to=? AND k.status IN ('À réaliser','En cours') AND k.due_date<=? ORDER BY k.due_date",
                           (u["id"], today().isoformat()))
    upcoming = task_rows("k.assigned_to=? AND k.status='À réaliser' AND k.due_date>? ORDER BY k.due_date", (u["id"], today().isoformat()))
    history = task_rows("k.assigned_to=? AND k.status NOT IN ('À réaliser','En cours') ORDER BY k.due_date DESC, k.id DESC LIMIT 40", (u["id"],))
    return render_template("tasks.html", open_tasks=open_tasks, upcoming=upcoming, history=history, k=user_kpis(u["id"]))


def tasks_simulation():
    """Administrateur : toutes les checklists de son périmètre, exécutables en simulation (rien n'est enregistré)."""
    f = page_filters(GEO_KEYS)
    clause, args = data_scope("e.line_id", "e.sga_id")
    for col, key in (("e.line_id IN (SELECT id FROM lines WHERE plant_id=?)", "plant"), ("e.line_id=?", "line"), ("e.sga_id=?", "sga"),
                     ("e.id=?", "equipment")):
        if f[key]:
            clause += " AND " + col; args = args + [f[key]]
    rows = q("""SELECT c.id, c.code, c.name, c.activity_type, e.name eq_name, s.name sga_name, l.name line_name,
               (SELECT COUNT(*) FROM checklist_items ci WHERE ci.checklist_id=c.id) n_items,
               (SELECT COALESCE(SUM(ci.duration_min),0) FROM checklist_items ci WHERE ci.checklist_id=c.id) std,
               (SELECT GROUP_CONCAT(pu.name, ', ') FROM checklist_people cp JOIN users pu ON pu.id=cp.user_id WHERE cp.checklist_id=c.id) resp_names
               FROM checklists c JOIN equipment e ON e.id=c.equipment_id JOIN lines l ON l.id=e.line_id LEFT JOIN sga s ON s.id=e.sga_id
               WHERE c.active=1 AND """ + clause + " ORDER BY l.name, s.name, e.position, c.code", args)
    n_real = q("SELECT COUNT(*) n FROM tasks WHERE assigned_to=? AND status IN ('À réaliser','En cours')", (g.user["id"],), one=True)["n"]
    return render_template("tasks_sim.html", rows=rows, f=f, n_real=n_real, **filter_options(f))


@app.route("/tasks/simulation/<int:cid>")
def task_simulation(cid):
    """Exécution simulée d'une checklist, comme un opérateur : tout se passe dans le navigateur, rien n'est enregistré
    (aucune tâche, aucun TAG, aucun impact sur les taux de réalisation)."""
    if not can("tasks_simulate"):
        abort(403)
    cl = load_checklist(cid)
    items = q("""SELECT ci.*, d.id doc_id, d.title doc_title, d.doc_type, d.file, d.url FROM checklist_items ci
                 LEFT JOIN documents d ON d.id=ci.doc_id WHERE ci.checklist_id=? ORDER BY ci.position""", (cid,))
    eq = q("SELECT * FROM equipment WHERE id=?", (cl["equipment_id"],), one=True)
    docs = q("SELECT * FROM documents WHERE equipment_id=? ORDER BY doc_type, title", (cl["equipment_id"],))
    std = sum(i["duration_min"] or 0 for i in items)
    return render_template("task_sim.html", cl=cl, items=items, eq=eq, docs=docs, std=std)


def load_task(task_id):
    t = q("""SELECT k.*, c.name cl_name, COALESCE((SELECT SUM(ti.duration_min) FROM task_items ti WHERE ti.task_id=k.id), c.duration_min) std,
               COALESCE((SELECT GROUP_CONCAT(DISTINCT ti.organe) FROM task_items ti WHERE ti.task_id=k.id AND ti.organe!=''), c.organe) organe,
               COALESCE((SELECT GROUP_CONCAT(DISTINCT ti.frequency) FROM task_items ti WHERE ti.task_id=k.id), c.frequency) frequency, c.sop_url, c.machine_state, c.people,
             c.equipment_id, c.code cl_code, c.countermeasure, e.name eq_name, e.sga_id, e.line_id eq_line_id, u.name user_name
             FROM tasks k JOIN checklists c ON c.id=k.checklist_id JOIN equipment e ON e.id=c.equipment_id
             LEFT JOIN users u ON u.id=k.assigned_to WHERE k.id=?""", (task_id,), one=True)
    if not t:
        abort(404)
    ensure_line(t["eq_line_id"])
    return t


def can_view_task(t):
    if t["assigned_to"] == g.user["id"] or is_admin() or can("checklists_manage"):
        return True
    ids = scope_sga_ids()
    return ids is None or t["sga_id"] in ids


@app.route("/tasks/<int:task_id>")
def task_run(task_id):
    t = load_task(task_id)
    if not can_view_task(t):
        abort(403)
    items = q("""SELECT i.*, tg.tag_code, d.id doc_id, d.title doc_title, d.doc_type doc_type, d.file, d.url FROM task_items i
                 LEFT JOIN tags tg ON tg.id=i.tag_id LEFT JOIN checklist_items ci ON ci.id=i.checklist_item_id
                 LEFT JOIN documents d ON d.id=ci.doc_id WHERE i.task_id=? ORDER BY i.position""", (task_id,))
    editable = t["assigned_to"] == g.user["id"] and t["status"] in TASK_OPEN and can("tasks_exec")
    docs = q("SELECT * FROM documents WHERE equipment_id=? ORDER BY doc_type", (t["equipment_id"],))
    return render_template("task_run.html", t=t, items=items, editable=editable, docs=docs,
                           all_done=all(i["ok"] is not None for i in items))


@app.route("/tasks/<int:task_id>/item/<int:item_id>", methods=["POST"])
def task_item(task_id, item_id):
    t = load_task(task_id)
    if t["assigned_to"] != g.user["id"] or t["status"] not in TASK_OPEN:
        abort(403)
    mins = _int(request.form.get("actual_min"))
    if not mins or mins < 1 or mins > 1440:
        flash("Renseignez la durée réelle de cette tâche (en minutes, entre 1 et 1440).", "error")
        return redirect(url_for("task_run", task_id=task_id))
    if request.form.get("nok"):
        # non conforme : le point est marqué NOK avec sa durée ; lancer un TAG reste possible mais facultatif
        ex("UPDATE task_items SET ok=0, validated_at=?, actual_min=? WHERE id=? AND task_id=?", (now(), mins, item_id, task_id))
        if t["status"] == "À réaliser":
            ex("UPDATE tasks SET status='En cours', started_at=? WHERE id=?", (now(), task_id))
        return redirect(url_for("task_run", task_id=task_id))
    ex("UPDATE task_items SET ok=1, validated_at=?, actual_min=? WHERE id=? AND task_id=?", (now(), mins, item_id, task_id))
    if t["status"] == "À réaliser":
        ex("UPDATE tasks SET status='En cours', started_at=? WHERE id=?", (now(), task_id))
    return redirect(url_for("task_run", task_id=task_id))


@app.route("/tasks/<int:task_id>/item/<int:item_id>/reset", methods=["POST"])
def task_item_reset(task_id, item_id):
    t = load_task(task_id)
    if t["assigned_to"] != g.user["id"] or t["status"] not in TASK_OPEN:
        abort(403)
    ex("UPDATE task_items SET ok=NULL, validated_at=NULL, actual_min=NULL WHERE id=? AND task_id=? AND tag_id IS NULL", (item_id, task_id))
    return redirect(url_for("task_run", task_id=task_id))


@app.route("/tasks/<int:task_id>/finish", methods=["POST"])
def task_finish(task_id):
    t = load_task(task_id)
    if t["assigned_to"] != g.user["id"] or t["status"] not in TASK_OPEN:
        abort(403)
    pending = q("SELECT COUNT(*) n FROM task_items WHERE task_id=? AND ok IS NULL", (task_id,), one=True)["n"]
    if pending:
        flash("Tous les points doivent être validés avant de terminer la tâche.", "error")
        return redirect(url_for("task_run", task_id=task_id))
    # durée de la tâche = somme des durées réelles déclarées point par point (durée standard pour un ancien point sans saisie)
    dur = q("SELECT SUM(COALESCE(actual_min, duration_min, 0)) n FROM task_items WHERE task_id=?", (task_id,), one=True)["n"] or 1
    started = t["started_at"] or now()
    ex("UPDATE tasks SET status='Réalisée', completed_at=?, started_at=?, duration_min=?, reject_comment=NULL WHERE id=?",
       (now(), started, dur, task_id))
    flash("Tâche terminée : elle est envoyée au chef d'équipe pour confirmation.", "success")
    return redirect(url_for("home"))


@app.route("/confirm/task/<int:task_id>", methods=["POST"])
@require("confirm")
def confirm_task(task_id):
    t = load_task(task_id)
    if request.form.get("action") == "reject":
        comment = request.form.get("comment", "").strip()
        if not comment:
            flash("Un commentaire est obligatoire pour rejeter.", "error")
            return redirect(request.referrer or url_for("home"))
        ex("UPDATE tasks SET status='À réaliser', reject_comment=?, completed_at=NULL WHERE id=?", (comment, task_id))
        ex("UPDATE task_items SET ok=NULL, validated_at=NULL, actual_min=NULL WHERE task_id=? AND tag_id IS NULL", (task_id,))
        flash("Tâche rejetée : elle revient chez %s." % t["user_name"], "success")
    else:
        ex("UPDATE tasks SET status='Confirmée', confirmed_by=?, confirmed_at=? WHERE id=?", (g.user["id"], now(), task_id))
        flash("Tâche confirmée.", "success")
    return redirect(request.referrer or url_for("home"))


@app.route("/confirm/tag/<int:tag_id>", methods=["POST"])
@require("confirm")
def confirm_tag(tag_id):
    tag = load_tag(tag_id)
    if request.form.get("action") == "reject":
        comment = request.form.get("comment", "").strip() or "Traitement non conforme"
        ex("UPDATE tags SET status='En cours', resolved_at=NULL, updated_at=? WHERE id=?", (now(), tag_id))
        ex("INSERT INTO tag_history(tag_id,user_id,from_status,to_status,comment,at) VALUES(?,?,?,?,?,?)",
           (tag_id, g.user["id"], tag["status"], "En cours", "Rejeté : " + comment, now()))
        flash("TAG renvoyé en cours de traitement.", "success")
    else:
        ex("UPDATE tags SET confirmed_by=?, confirmed_at=? WHERE id=?", (g.user["id"], now(), tag_id))
        ex("INSERT INTO tag_history(tag_id,user_id,from_status,to_status,comment,at) VALUES(?,?,?,?,?,?)",
           (tag_id, g.user["id"], tag["status"], tag["status"], "Traitement confirmé", now()))
        flash("Traitement du TAG confirmé.", "success")
    return redirect(request.referrer or url_for("home"))


# ---------------------------------------------------------------------------
# TAGs
# ---------------------------------------------------------------------------
def load_tag(tag_id):
    t = q("""SELECT t.*, e.name eq_name, e.reference eq_ref, e.line_id eq_line_id, s.name sga_name, l.name line_name, p.name plant_name,
             ob.name observed_name, tr.name treated_name, cf.name confirmed_name
             FROM tags t JOIN equipment e ON e.id=t.equipment_id LEFT JOIN sga s ON s.id=t.sga_id
             JOIN lines l ON l.id=e.line_id JOIN plants p ON p.id=l.plant_id
             LEFT JOIN users ob ON ob.id=t.observed_by LEFT JOIN users tr ON tr.id=t.treated_by
             LEFT JOIN users cf ON cf.id=t.confirmed_by WHERE t.id=?""", (tag_id,), one=True)
    if not t:
        abort(404)
    ensure_line(t["eq_line_id"])
    return t


def tag_query(extra="", args=()):
    if can("tags_edit_plant"):   # peut modifier tous les TAGs de ses usines : il les voit tous
        clause, sargs = in_clause("e.line_id", allowed_line_ids())
    else:
        clause, sargs = data_scope("e.line_id", "t.sga_id")
    return q("""SELECT t.*, e.name eq_name, e.line_id eq_line_id, s.name sga_name, l.name line_name, ob.name observed_name, tr.name treated_name
               FROM tags t JOIN equipment e ON e.id=t.equipment_id LEFT JOIN sga s ON s.id=t.sga_id
               JOIN lines l ON l.id=e.line_id
               LEFT JOIN users ob ON ob.id=t.observed_by LEFT JOIN users tr ON tr.id=t.treated_by
               WHERE """ + clause + extra, sargs + list(args))


def tag_filters():
    f = page_filters(GEO_KEYS + ("type", "status", "anomaly", "search", "observer") + PERIOD_KEYS)
    extra, args = "", []
    for col, key in (("l.plant_id", "plant"), ("e.line_id", "line"), ("t.sga_id", "sga"), ("t.equipment_id", "equipment"),
                     ("t.type", "type"), ("t.status", "status"), ("t.anomaly_type", "anomaly"), ("t.observed_by", "observer")):
        if f[key]:
            extra += " AND %s=?" % col
            args.append(f[key])
    ps, pa = period_sql("COALESCE(t.observed_at, t.created_at)", f)
    extra += ps
    args += pa
    if f["search"]:
        extra += " AND (t.tag_code LIKE ? OR t.description LIKE ? OR t.organe LIKE ? OR e.name LIKE ?)"
        args += ["%" + f["search"] + "%"] * 4
    return f, extra, args


def assignable_users(sga_id=None):
    clause, args = in_clause("us.sga_id", [sga_id] if sga_id else scope_sga_ids())
    uc, ua = users_scope("u.id")
    rows = q("SELECT DISTINCT u.* FROM users u JOIN user_sga us ON us.user_id=u.id WHERE u.active=1 AND " + clause + " AND " + uc +
             " ORDER BY CASE u.role WHEN 'Opérateur' THEN 0 WHEN 'Technicien' THEN 1 ELSE 2 END, u.name", args + ua)
    if not rows:
        rows = q("SELECT * FROM users u WHERE active=1 AND role IN ('Opérateur','Technicien') AND " + uc + " ORDER BY name", ua)
    return rows


@app.route("/tags")
def tags_board():
    f, extra, args = tag_filters()
    rows = tag_query(extra + " ORDER BY t.created_at DESC", args)
    board = {tt["key"]: {s: [] for s in STATUSES} for tt in TAG_TYPES}
    for t in rows:
        if t["type"] in board and t["status"] in STATUSES:
            board[t["type"]][t["status"]].append(t)
    sel_sga = q("SELECT s.*, l.name line_name, p.name plant_name FROM sga s JOIN lines l ON l.id=s.line_id JOIN plants p ON p.id=l.plant_id WHERE s.id=?",
                (f["sga"],), one=True) if f["sga"] else None
    if sel_sga and not line_allowed(sel_sga["line_id"]):
        sel_sga = None
    return render_template("tags_board.html", board=board, f=f, sel_sga=sel_sga, users=active_users(), count=len(rows),
                           observers=filter_people(active_users(), f), **filter_options(f))


@app.route("/tags/registre")
def tags_list():
    f, extra, args = tag_filters()
    rows = tag_query(extra + " ORDER BY t.created_at DESC", args)
    return render_template("tags_list.html", rows=rows, f=f, users=assignable_users(), observers=filter_people(active_users(), f),
                           **filter_options(f))


@app.route("/tags/registre/export.xlsx")
def tags_export():
    """Extraction Excel du registre des TAGs (administrateur), avec les filtres de la page."""
    if not is_admin():
        abort(403)
    import io
    from flask import send_file
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    f, extra, args = tag_filters()
    rows = tag_query(extra + " ORDER BY t.created_at DESC", args)
    names = {u["id"]: u["name"] for u in q("SELECT id, name FROM users")}

    def when(v):
        v = (v or "")[:19]
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
            try:
                return dt.datetime.strptime(v, fmt)
            except ValueError:
                pass
        try:
            return dt.datetime.strptime(v, "%Y-%m-%d").date()
        except ValueError:
            return v or None

    cols = [("Code", 12), ("Type", 9), ("Type d'anomalie", 24), ("SGA", 18), ("Machine", 32), ("Organe", 20),
            ("Description", 50), ("Découverte par", 20), ("Date d'observation", 18), ("Date de création", 18),
            ("Statut", 14), ("Validé par", 20), ("Date de validation", 18), ("N° avis SAP", 14), ("N° OT", 14),
            ("Traitée par", 20), ("Début traitement", 18), ("Date de résolution", 18), ("Contre-mesure", 40), ("Photo", 8)]
    wb = Workbook()
    ws = wb.active
    ws.title = "Registre des TAGs"
    ws.append([c for c, _ in cols])
    for t in rows:
        ws.append([t["tag_code"], TAG_TYPE.get(t["type"], {}).get("label", t["type"]), t["anomaly_type"], t["sga_name"],
                   t["eq_name"], t["organe"], t["description"], t["observed_name"], when(t["observed_at"]), when(t["created_at"]),
                   STATUS_INFO.get(t["status"], {}).get("board", t["status"]), names.get(t["validated_by"]), when(t["validated_at"]),
                   t["sap_notif"], t["ot_number"] or t["sap_order"], t["treated_name"], when(t["treatment_start"]),
                   when(t["resolved_at"]), t["countermeasure"], "Oui" if t["photo"] else ("Archivée" if t["photo_archived"] else "Non")])
    head = PatternFill("solid", fgColor="C8102E")
    for i, (_, width) in enumerate(cols, 1):
        c = ws.cell(row=1, column=i)
        c.font, c.fill = Font(bold=True, color="FFFFFF"), head
        c.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(i)].width = width
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(vertical="top", wrap_text=c.column in (7, 19))
            if isinstance(c.value, dt.datetime):
                c.number_format = "dd/mm/yyyy hh:mm"
            elif isinstance(c.value, dt.date):
                c.number_format = "dd/mm/yyyy"
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    name = "registre_tags_%s.xlsx" % dt.datetime.now().strftime("%Y%m%d_%H%M")
    return send_file(out, as_attachment=True, download_name=name,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def active_users():
    uc, ua = users_scope("id")
    return q("SELECT id, name, role FROM users WHERE active=1 AND " + uc + " ORDER BY name", ua)


PHOTO_MAX_PX = 1600          # côté le plus long d'une photo enregistrée
PHOTO_SHRINK_FROM = 400 * 1024   # photos existantes : réduites au-delà de 400 Ko


def shrink_image(data):
    """Photo réduite (1600 px maxi, JPEG qualité 80, orientation corrigée) ; None si impossible ou pas plus légère.
    Une photo de téléphone de 3 à 5 Mo passe à environ 200 à 400 Ko, lisible sans perte utile."""
    try:
        import io
        from PIL import Image, ImageOps
        im = ImageOps.exif_transpose(Image.open(io.BytesIO(data)))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        im.thumbnail((PHOTO_MAX_PX, PHOTO_MAX_PX))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=80, optimize=True, progressive=True)
        small = out.getvalue()
        return small if len(small) < len(data) else None
    except Exception:   # Pillow absent, format non lu (HEIC…), fichier abîmé : la photo est gardée telle quelle
        return None


def save_photo(file):
    if not (file and file.filename):
        return ""
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic"):
        return ""
    stem = secure_filename("tag_%s_%s" % (dt.datetime.now().strftime("%Y%m%d%H%M%S%f"), g.user["id"]))
    data = file.read()
    small = shrink_image(data) if ext != ".gif" else None
    name = stem + (".jpg" if small else ext)
    with open(os.path.join(UPLOADS, name), "wb") as fh:
        fh.write(small or data)
    pg_store.save_file(name, os.path.join(UPLOADS, name))
    return name


def drop_photo_files(names):
    """Supprime des photos du disque local et de PostgreSQL."""
    names = [n for n in names if n]
    for n in names:
        try:
            os.remove(os.path.join(UPLOADS, os.path.basename(n)))
        except OSError:
            pass
    try:
        pg_store.delete_files(names)
    except Exception as e:
        print("Suppression des photos dans PostgreSQL impossible :", e)


def needs_sap(t):
    return t["type"] in sap.SAP_TYPES


def clean_ref(v):
    return "".join(ch for ch in (v or "") if ch.isalnum() or ch in "-/")


@app.route("/tags/new", methods=["GET", "POST"])
@require("tags_create")
def tag_new():
    equipment = scoped_equipment()
    users = active_users()
    if request.method == "POST":
        form = forced_form(request.form)
        e = q("SELECT * FROM equipment WHERE id=?", (form.get("equipment_id") or 0,), one=True)
        errors = []
        if form.get("type") not in TAG_TYPE:
            errors.append("Choisissez le type d'étiquette (AM, RCM ou Safety).")
        if form.get("anomaly_type") not in ANOMALY_TYPES:
            errors.append("Choisissez le type d'anomalie.")
        if not e or e["id"] not in [x["id"] for x in equipment]:
            errors.append("Choisissez la machine.")
        if not form.get("description", "").strip():
            errors.append("Décrivez l'anomalie.")
        observer = q("SELECT id FROM users WHERE id=? AND active=1", (form.get("observed_by") or 0,), one=True)
        if observer and observer["id"] not in [x["id"] for x in users]:
            observer = None
        if not observer:
            errors.append("Choisissez la personne qui a découvert l'anomalie.")
        if errors:
            for er in errors:
                flash(er, "error")
            return render_template("tag_form.html", equipment=equipment, v=form, users=users)
        photo = save_photo(request.files.get("photo"))
        n = q("SELECT COALESCE(MAX(id),0)+1 n FROM tags", one=True)["n"]
        code = "TAG-%04d" % n
        while q("SELECT 1 FROM tags WHERE tag_code=?", (code,), one=True):
            n += 1
            code = "TAG-%04d" % n
        tid = ex("""INSERT INTO tags(tag_code,type,anomaly_type,equipment_id,sga_id,line_id,organe,description,photo,
                 observed_by,observed_at,created_at,ot_number,status,updated_at,created_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'', 'Nouveau', ?, ?)""",
                 (code, form["type"], form["anomaly_type"], e["id"], e["sga_id"], e["line_id"], form.get("organe", "").strip(),
                  form["description"].strip(), photo, observer["id"], form.get("observed_at") or today().isoformat(), now(), now(),
                  g.user["id"]))
        ex("INSERT INTO tag_history(tag_id,user_id,from_status,to_status,comment,at) VALUES(?,?,?,?,?,?)",
           (tid, g.user["id"], None, "Nouveau", "TAG créé", now()))
        item_id = form.get("task_item_id")
        if item_id:
            it = q("SELECT i.*, k.assigned_to, k.id task_id FROM task_items i JOIN tasks k ON k.id=i.task_id WHERE i.id=?", (item_id,), one=True)
            if it and it["assigned_to"] == g.user["id"]:
                ex("UPDATE task_items SET ok=0, validated_at=?, tag_id=? WHERE id=?", (now(), tid, item_id))
                ex("UPDATE tasks SET status='En cours', started_at=COALESCE(started_at, ?) WHERE id=? AND status='À réaliser'", (now(), it["task_id"]))
                flash("%s créé et rattaché au point non conforme." % code, "success")
                return redirect(url_for("task_run", task_id=it["task_id"]))
        msg = "%s créé : il apparaît dans « Anomalies découvertes »." % code
        if form["type"] in sap.SAP_TYPES:
            msg += " Il doit maintenant être validé par le chef d'équipe production (création de l'avis SAP)."
        flash(msg, "success")
        return redirect(url_for("tag_detail", tag_id=tid))
    v = {k: request.args.get(k, "") for k in ("type", "equipment_id", "organe", "description", "task_item_id")}
    v["observed_by"] = ""
    return render_template("tag_form.html", equipment=equipment, v=v, users=users)


@app.route("/tags/<int:tag_id>")
def tag_detail(tag_id):
    t = load_tag(tag_id)
    if not (is_admin() or can("tags_all") or can("tags_edit_plant") or in_data_scope(t["eq_line_id"], t["sga_id"])
            or t["observed_by"] == g.user["id"]):
        abort(403)
    history = q("SELECT h.*, u.name user_name FROM tag_history h LEFT JOIN users u ON u.id=h.user_id WHERE h.tag_id=? ORDER BY h.at, h.id", (tag_id,))
    cms = q("""SELECT m.*, c.code cl_code, c.name cl_name FROM countermeasures m LEFT JOIN checklists c ON c.id=m.checklist_id
               WHERE m.tag_id=? ORDER BY m.id""", (tag_id,))
    pdr = q("SELECT * FROM pdr_requests WHERE tag_id=? ORDER BY id DESC", (tag_id,))
    idx = STATUSES.index(t["status"]) if t["status"] in STATUSES else 0
    targets = []
    blocked = needs_sap(t) and not t["sap_notif"]
    if can_act_on_tag(t) and not blocked:
        if is_admin():
            targets = [s for s in STATUSES if s != t["status"]]
        elif idx + 1 < len(STATUSES):
            targets = [STATUSES[idx + 1]]
        if "Contre-mesure" in targets and not can("countermeasure"):
            targets.remove("Contre-mesure")
    sap_payload = SAP["notif_payload"](t, g.user) if needs_sap(t) else None
    can_validate = can("tag_validate") and needs_sap(t) and not t["sap_notif"]
    sap_log = q("SELECT l.*, u.name user_name FROM sap_log l LEFT JOIN users u ON u.id=l.user_id WHERE l.tag_id=? ORDER BY l.id DESC LIMIT 10", (tag_id,))
    validated_name = q("SELECT name FROM users WHERE id=?", (t["validated_by"],), one=True) if t["validated_by"] else None
    return render_template("tag_detail.html", sap_payload=sap_payload, can_validate=can_validate, blocked=blocked,
                           sap_log=sap_log, validated_name=validated_name["name"] if validated_name else "",
                           t=t, history=history, cms=cms, pdr=pdr, targets=targets, users=active_users(),
                           can_owner_edit=(not is_admin()) and can_owner_edit(t))


@app.route("/tags/<int:tag_id>/validate", methods=["POST"])
@require("tag_validate")
def tag_validate(tag_id):
    """Validation d'un TAG RCM / Safety par le chef d'équipe production : le N° de l'avis SAP créé est obligatoire."""
    t = load_tag(tag_id)
    ids = scope_sga_ids()
    team = [m["id"] for m in team_members()] if g.user["role"] in CHEF_ROLES else []
    other_chef = q("""SELECT s.id FROM users o JOIN users s ON s.id=o.supervisor_id
                      WHERE o.id=? AND s.role=? AND s.id!=?""", (t["observed_by"], g.user["role"], g.user["id"]), one=True)
    in_scope = (ids is None or t["sga_id"] in ids or (wide_role() and line_allowed(t["eq_line_id"]))) and not (g.user["role"] in CHEF_ROLES and other_chef)
    if not (is_admin() or in_scope or t["observed_by"] in team):
        abort(403)
    back = url_for("tag_detail", tag_id=tag_id, validate=1)
    if not needs_sap(t):
        flash("Seuls les TAGs RCM et Safety passent par un avis SAP.", "error")
        return redirect(url_for("tag_detail", tag_id=tag_id))
    if t["sap_notif"]:
        flash("Ce TAG a déjà l'avis SAP %s." % t["sap_notif"], "error")
        return redirect(url_for("tag_detail", tag_id=tag_id))
    notif = clean_ref(request.form.get("sap_notif"))
    if not notif:
        flash("Le N° de l'avis SAP est obligatoire pour valider le TAG.", "error")
        return redirect(back)
    dup = q("SELECT tag_code FROM tags WHERE sap_notif=? AND id!=?", (notif, tag_id), one=True)
    if dup:
        flash("L'avis %s est déjà rattaché au %s. Vérifiez le numéro." % (notif, dup["tag_code"]), "error")
        return redirect(back)
    who = g.user["sap_user"] or g.user["name"]
    ex("""UPDATE tags SET validated_by=?, validated_at=?, sap_notif=?, sap_created_by=?, sap_sent_at=?, sap_status=?,
          updated_at=? WHERE id=?""", (g.user["id"], now(), notif, who, now(), "Avis créé", now(), tag_id))
    ex("INSERT INTO tag_history(tag_id,user_id,from_status,to_status,comment,at) VALUES(?,?,?,?,?,?)",
       (tag_id, g.user["id"], t["status"], t["status"], "Validé par %s — avis SAP %s" % (g.user["name"], notif), now()))
    sap.log(tag_id, "Validation / avis SAP", True, "Avis %s saisi par %s" % (notif, g.user["name"]))
    flash("%s validé : avis SAP %s. Le TAG peut maintenant passer en traitement." % (t["tag_code"], notif), "success")
    return redirect(request.form.get("next") or url_for("tag_detail", tag_id=tag_id))


# ---------------------------------------------------------------------------
# Saisie en masse des N° d'avis SAP (administrateur) — reprise ponctuelle
# ---------------------------------------------------------------------------
def _norm_tag_code(v):
    """« TAG-0012 », « tag 12 », « 12 » → « TAG-0012 »."""
    v = (v or "").strip().upper().replace(" ", "")
    digits = "".join(ch for ch in v if ch.isdigit())
    if digits and (v.startswith("TAG") or v.isdigit()):
        return "TAG-%04d" % int(digits)
    return v


def _plain(v):
    """Minuscules sans accents ni espaces superflus, pour retrouver une personne par son nom."""
    import unicodedata
    v = unicodedata.normalize("NFKD", str(v or "")).encode("ascii", "ignore").decode()
    return " ".join(v.lower().split())


def _bulk_rows_from_file():
    """Lignes (code TAG, N° avis, traité par) depuis un fichier Excel (.xlsx) ou CSV."""
    rows = []
    f = request.files.get("file")
    if not f or not f.filename:
        return None
    if f.filename.lower().endswith(".xlsx"):
        from openpyxl import load_workbook
        ws = load_workbook(f.stream, read_only=True, data_only=True).worksheets[0]
        for r in ws.iter_rows(values_only=True):
            r = list(r or []) + [None, None, None]
            rows.append(tuple("" if x is None else str(x) for x in r[:3]))
    else:
        text = f.stream.read().decode("utf-8-sig", errors="replace")
        for line in text.splitlines():
            parts = line.replace(";", "\t").replace(",", "\t").split("\t") + ["", "", ""]
            rows.append(tuple(parts[:3]))
    # les nombres Excel peuvent arriver sous la forme « 10004901.0 »
    return [(c.strip(), n.strip()[:-2] if n.strip().endswith(".0") else n.strip(), w.strip()) for c, n, w in rows]


@app.route("/admin/avis-en-masse", methods=["GET", "POST"])
def bulk_notifications():
    """Import Excel (administrateur) : Code TAG | N° avis SAP | Traité par.
    Le N° d'avis est enregistré (le TAG est validé) et le TAG passe « En cours de traitement »."""
    if not is_admin():
        abort(403)
    report, done, blanks = None, False, 0
    if request.method == "POST":
        apply_now = request.form.get("action") == "import"
        overwrite = request.form.get("overwrite") == "1"
        rows = _bulk_rows_from_file()
        if rows is None:
            flash("Choisissez le fichier Excel à importer.", "error")
            return redirect(url_for("bulk_notifications"))
        people = {}
        for u in q("SELECT id, name, username FROM users WHERE active=1"):
            people.setdefault(_plain(u["name"]), u)
            people.setdefault(_plain(u["username"]), u)
        seen_codes, seen_notifs, report = set(), {}, []
        for raw_code, raw_notif, raw_who in rows:
            code, notif = _norm_tag_code(raw_code), clean_ref(raw_notif)
            if not code or not any(ch.isdigit() for ch in code):
                continue  # ligne vide ou en-tête
            if not notif:
                blanks += 1  # avis pas encore créé : le TAG reste à valider par le chef d'équipe
                continue
            line = dict(code=code, notif=notif, who=raw_who, ok=False, msg="", set_notif=False, move=False)
            t = q("SELECT * FROM tags WHERE tag_code=?", (code,), one=True)
            person = people.get(_plain(raw_who)) if raw_who else None
            if not t:
                line["msg"] = "TAG introuvable"
            elif t["type"] not in sap.SAP_TYPES:
                line["msg"] = "TAG AM : pas d'avis SAP"
            elif code in seen_codes:
                line["msg"] = "TAG en double dans le fichier"
            elif notif in seen_notifs:
                line["msg"] = "Avis déjà utilisé plus haut pour %s" % seen_notifs[notif]
            elif raw_who and not person:
                line["msg"] = "« %s » : personne inconnue sur la plateforme" % raw_who
            elif t["sap_notif"] and t["sap_notif"] != notif and not overwrite:
                line["msg"] = "A déjà l'avis %s (cocher « remplacer » pour le changer)" % t["sap_notif"]
            elif q("SELECT 1 FROM tags WHERE sap_notif=? AND id!=?", (notif, t["id"]), one=True):
                line["msg"] = "Avis déjà rattaché au %s" % q("SELECT tag_code FROM tags WHERE sap_notif=? AND id!=?", (notif, t["id"]), one=True)["tag_code"]
            else:
                line.update(tag=t, person=person, set_notif=t["sap_notif"] != notif, move=bool(person) and t["status"] == "Nouveau")
                parts = []
                if line["set_notif"]:
                    parts.append(("avis remplacé (%s)" % t["sap_notif"]) if t["sap_notif"] else "avis enregistré")
                if line["move"]:
                    parts.append("→ En cours, traité par %s" % person["name"])
                elif not person:
                    parts.append("statut inchangé (« Traité par » vide)")
                elif t["status"] != "Nouveau":
                    parts.append("déjà « %s »" % t["status"])
                line["ok"] = line["set_notif"] or line["move"]
                line["msg"] = ", ".join(parts) if line["ok"] else "Déjà à jour"
                line["skip"] = not line["ok"]
            seen_codes.add(code)
            seen_notifs.setdefault(notif, code)
            report.append(line)
        if apply_now:
            n_notif = n_move = 0
            for line in report:
                if not line["ok"]:
                    continue
                t, person = line["tag"], line["person"]
                if line["set_notif"]:
                    ex("""UPDATE tags SET sap_notif=?, validated_by=COALESCE(validated_by, ?), validated_at=COALESCE(validated_at, ?),
                          sap_created_by=COALESCE(sap_created_by, ?), sap_sent_at=COALESCE(sap_sent_at, ?),
                          sap_status=COALESCE(sap_status, 'Avis créé'), updated_at=? WHERE id=?""",
                       (line["notif"], g.user["id"], now(), g.user["name"], now(), now(), t["id"]))
                    n_notif += 1
                if line["move"]:
                    ex("""UPDATE tags SET status='En cours', treated_by=?, treatment_start=COALESCE(treatment_start, ?),
                          confirmed_by=NULL, confirmed_at=NULL, resolved_at=NULL, updated_at=? WHERE id=?""",
                       (person["id"], now(), now(), t["id"]))
                    n_move += 1
                ex("INSERT INTO tag_history(tag_id,user_id,from_status,to_status,comment,at) VALUES(?,?,?,?,?,?)",
                   (t["id"], g.user["id"], t["status"], "En cours" if line["move"] else t["status"],
                    "Import Excel par %s : avis SAP %s%s" % (g.user["name"], line["notif"],
                                                             ", traité par %s" % person["name"] if line["move"] else ""), now()))
            done = True
            flash("Import terminé : %d avis enregistré%s, %d TAG%s passé%s en cours de traitement."
                  % (n_notif, "s" if n_notif > 1 else "", n_move, "s" if n_move > 1 else "", "s" if n_move > 1 else ""),
                  "success" if (n_notif or n_move) else "error")
    pending = q("""SELECT COUNT(*) n FROM tags WHERE type IN ('RCM','SAFETY') AND (sap_notif IS NULL OR sap_notif='' OR status='Nouveau')""", one=True)["n"]
    return render_template("bulk_notifications.html", report=report, done=done, pending=pending, blanks=blanks,
                           ok_count=sum(1 for r in (report or []) if r["ok"]))


@app.route("/admin/avis-en-masse/modele.xlsx")
def bulk_notifications_template():
    """Modèle Excel : TAGs RCM / Safety sans avis ou encore « découverts », avec les colonnes à remplir."""
    if not is_admin():
        abort(403)
    import io
    from flask import send_file
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    rows = q("""SELECT t.tag_code, t.type, t.sap_notif, e.reference, e.name eq_name, t.organe, t.description, t.observed_at
                FROM tags t JOIN equipment e ON e.id=t.equipment_id
                WHERE t.type IN ('RCM','SAFETY') AND (t.sap_notif IS NULL OR t.sap_notif='' OR t.status='Nouveau')
                ORDER BY t.tag_code""")
    names = [u["name"] for u in active_users()]
    wb = Workbook()
    ws = wb.active
    ws.title = "Import"
    ws.append(["Code TAG", "N° avis SAP", "Traité par", "Type", "Réf. machine", "Machine", "Organe", "Description", "Date d'observation"])
    for r in rows:
        ws.append([r["tag_code"], r["sap_notif"] or None, None, "Safety" if r["type"] == "SAFETY" else "RCM", r["reference"],
                   r["eq_name"], r["organe"], r["description"], r["observed_at"]])
    for i, w in enumerate([12, 16, 26, 9, 14, 30, 18, 60, 16], 1):
        c = ws.cell(row=1, column=i)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="C8102E" if i in (2, 3) else "1E1A1D")
        ws.column_dimensions[c.column_letter].width = w
    last = max(ws.max_row, 2) + 200
    for row in ws.iter_rows(min_row=2, max_row=last, min_col=2, max_col=3):
        for c in row:
            c.fill = PatternFill("solid", fgColor="FFF4A8")
            if c.column == 2:
                c.number_format = "@"  # texte : Excel ne transforme pas les numéros
    # liste déroulante des personnes de la plateforme pour « Traité par »
    ref = wb.create_sheet("Personnes")
    for n in names:
        ref.append([n])
    ref.sheet_state = "hidden"
    if names:
        dv = DataValidation(type="list", formula1="=Personnes!$A$1:$A$%d" % len(names), allow_blank=True,
                            showErrorMessage=True, errorTitle="Personne inconnue",
                            error="Choisissez une personne de la liste (utilisateurs de la plateforme).")
        ws.add_data_validation(dv)
        dv.add("C2:C%d" % last)
    ws.freeze_panes = "D2"
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return send_file(out, as_attachment=True, download_name="import_avis_%s.xlsx" % dt.date.today().isoformat(),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.route("/tags/<int:tag_id>/move", methods=["POST"])
def tag_move(tag_id):
    t = load_tag(tag_id)
    wants_json = request.headers.get("X-Requested-With") == "fetch"
    target = request.form.get("to") or (request.get_json(silent=True) or {}).get("to")

    def fail(msg):
        if wants_json:
            return jsonify(ok=False, message=msg), 400
        flash(msg, "error")
        return redirect(request.referrer or url_for("tag_detail", tag_id=tag_id))

    if target not in STATUSES or target == t["status"]:
        return fail("Statut cible invalide.")
    if not can_act_on_tag(t):
        return fail("Vous n'avez pas le droit de déplacer ce TAG.")
    if needs_sap(t) and not t["sap_notif"] and target != "Nouveau":
        return fail("%s doit d'abord être validé par le chef d'équipe production, avec le N° de l'avis SAP." % t["tag_code"])
    cur_i, new_i = STATUSES.index(t["status"]), STATUSES.index(target)
    if not is_admin() and new_i != cur_i + 1:
        return fail("Un TAG descend d'un niveau à la fois. Seul l'administrateur peut le remonter.")
    if target == "Contre-mesure":
        if not can("countermeasure"):
            return fail("Le passage en contre-mesure est réservé à l'administrateur.")
        url = url_for("tag_countermeasure", tag_id=tag_id)
        return jsonify(ok=True, redirect=url) if wants_json else redirect(url)
    sets, vals = ["status=?", "updated_at=?", "confirmed_by=NULL", "confirmed_at=NULL"], [target, now()]
    comment = request.form.get("comment", "")
    ot = clean_ref(request.form.get("ot_number")) if needs_sap(t) else ""
    treated_form = request.form.get("treated_by")
    if treated_form and _int(treated_form) not in [u["id"] for u in active_users()]:
        return fail("Personne inconnue.")
    if target == "En cours":
        sets += ["treated_by=?", "treatment_start=COALESCE(treatment_start, ?)"]
        vals += [treated_form or t["treated_by"] or g.user["id"], now()]
    if target == "Traité":
        treated_by = treated_form or t["treated_by"]
        if not treated_by:
            return fail("Indiquez la personne qui a traité l'anomalie.")
        comment = (comment or "").strip()            # commentaire facultatif
        sets += ["treat_comment=?"]
        vals += [comment[:1000] or None]
        if needs_sap(t) and not (ot or t["ot_number"]):
            return fail("Le N° d'OT est obligatoire pour passer un TAG %s en « Traité »." % TAG_TYPE[t["type"]]["label"])
        sets += ["resolved_at=?", "treated_by=?", "treatment_start=COALESCE(treatment_start, ?)"]
        vals += [now(), treated_by, now()]
    if ot:
        sets += ["ot_number=?", "sap_order=?"]
        vals += [ot, ot]
    if new_i < 2:
        sets.append("resolved_at=NULL")
    if new_i < 1:
        sets += ["treatment_start=NULL", "treated_by=NULL"]
    ex("UPDATE tags SET " + ", ".join(sets) + " WHERE id=?", vals + [tag_id])
    ex("INSERT INTO tag_history(tag_id,user_id,from_status,to_status,comment,at) VALUES(?,?,?,?,?,?)",
       (tag_id, g.user["id"], t["status"], target, (comment + (" · OT %s" % ot if ot else "")) if comment else ("OT %s" % ot if ot else ""), now()))
    msg = "%s → %s" % (t["tag_code"], STATUS_INFO[target]["board"])
    if wants_json:
        return jsonify(ok=True, message=msg)
    flash(msg, "success")
    return redirect(request.referrer or url_for("tags_board"))


@app.route("/tags/<int:tag_id>/countermeasure", methods=["GET", "POST"])
@require("countermeasure")
def tag_countermeasure(tag_id):
    """La contre-mesure est enregistrée dans la liste des contre-mesures (elle n'est plus ajoutée automatiquement aux checklists)."""
    t = load_tag(tag_id)
    if needs_sap(t) and not t["sap_notif"]:
        flash("%s doit d'abord être validé par le chef d'équipe production (avis SAP)." % t["tag_code"], "error")
        return redirect(url_for("tag_detail", tag_id=tag_id))
    if request.method == "POST":
        f = request.form
        tasks = "\n".join(x.strip() for x in f.get("tasks", "").splitlines() if x.strip())
        errors = []
        if not f.get("countermeasure", "").strip():
            errors.append("Décrivez la contre-mesure.")
        if not tasks:
            errors.append("Indiquez au moins une tâche à réaliser.")
        if f.get("frequency") not in FREQUENCIES:
            errors.append("Choisissez la fréquence.")
        if errors:
            for er in errors:
                flash(er, "error")
            return render_template("countermeasure.html", t=t, v=f)
        ex("""INSERT INTO countermeasures(tag_id,equipment_id,organe,countermeasure,tasks,cil_type,tooling,duration_min,frequency,
              machine_state,people,sop_url,activity_type,status,created_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?, 'À intégrer', ?, ?)""",
           (tag_id, t["equipment_id"], f.get("organe", "").strip(), f["countermeasure"].strip(), tasks, f.get("cil_type") or None,
            f.get("tooling", "").strip(), int(f.get("duration_min") or 10), f["frequency"], f.get("machine_state", ""),
            int(f.get("people") or 1), f.get("sop_url", "").strip(), f.get("activity_type", "AM"), g.user["id"], now()))
        ex("UPDATE tags SET status='Contre-mesure', countermeasure=?, updated_at=?, resolved_at=COALESCE(resolved_at, ?) WHERE id=?",
           (f["countermeasure"].strip(), now(), now(), tag_id))
        ex("INSERT INTO tag_history(tag_id,user_id,from_status,to_status,comment,at) VALUES(?,?,?,?,?,?)",
           (tag_id, g.user["id"], t["status"], "Contre-mesure", "Contre-mesure enregistrée (à intégrer dans une checklist)", now()))
        flash("Contre-mesure enregistrée dans la liste des contre-mesures. Elle pourra être intégrée dans une checklist CILT.", "success")
        return redirect(url_for("tag_detail", tag_id=tag_id))
    v = {"organe": t["organe"], "frequency": "Hebdomadaire", "duration_min": 10, "people": 1,
         "activity_type": "RCM" if t["type"] == "RCM" else "AM", "machine_state": MACHINE_STATES[0], "cil_type": "I"}
    return render_template("countermeasure.html", t=t, v=v)


def can_owner_edit(t):
    """Modifier un TAG (pas le supprimer), hors administrateur :
    - droit « Modifier tous les TAGs de ses usines » : tout TAG d'une usine à laquelle la personne est affectée ;
    - sinon la personne qui a lancé le TAG, si l'usine du TAG l'autorise (Paramètres → Usines)."""
    p = q("SELECT p.id, p.owner_edit FROM lines l JOIN plants p ON p.id=l.plant_id WHERE l.id=?", (t["eq_line_id"],), one=True)
    if not p or not plant_allowed(p["id"]):
        return False
    if can("tags_edit_plant"):
        return True
    return bool(t["created_by"]) and t["created_by"] == g.user["id"] and bool(p["owner_edit"])


def owner_type_locked(t):
    """Le type ne change plus une fois le TAG validé (N° d'avis) ou sorti de « Anomalies découvertes »."""
    return bool(t["sap_notif"]) or t["status"] != "Nouveau"


@app.route("/tags/<int:tag_id>/edit", methods=["GET", "POST"])
def tag_edit(tag_id):
    t = load_tag(tag_id)
    if not is_admin():
        if not can_owner_edit(t):
            abort(403)
        return tag_edit_owner(t)
    equipment = scoped_equipment()
    if request.method == "POST":
        f = forced_form(request.form)
        e = q("SELECT * FROM equipment WHERE id=?", (f.get("equipment_id") or 0,), one=True)
        if f.get("type") not in TAG_TYPE or f.get("anomaly_type") not in ANOMALY_TYPES or not e \
                or not f.get("description", "").strip() or f.get("status") not in STATUSES:
            flash("Type, type d'anomalie, machine, description et statut sont obligatoires.", "error")
            return redirect(url_for("tag_edit", tag_id=tag_id))
        notif = clean_ref(f.get("sap_notif"))
        if notif and q("SELECT 1 FROM tags WHERE sap_notif=? AND id!=?", (notif, tag_id), one=True):
            flash("Ce N° d'avis est déjà rattaché à un autre TAG.", "error")
            return redirect(url_for("tag_edit", tag_id=tag_id))
        is_sap = f["type"] in sap.SAP_TYPES
        if is_sap and f["status"] != "Nouveau" and not notif:
            flash("Un TAG RCM / Safety hors « Découverte » doit avoir un N° d'avis SAP.", "error")
            return redirect(url_for("tag_edit", tag_id=tag_id))
        ot = clean_ref(f.get("ot_number")) if is_sap else ""
        photo = t["photo"]
        if f.get("remove_photo"):
            photo = ""
        new_photo = save_photo(request.files.get("photo"))
        if new_photo:
            photo = new_photo
        if t["photo"] and t["photo"] != photo:
            drop_photo_files([t["photo"]])   # l'ancienne photo ne reste pas stockée pour rien
        ex("""UPDATE tags SET type=?, anomaly_type=?, equipment_id=?, sga_id=?, line_id=?, organe=?, description=?, photo=?,
              observed_by=?, observed_at=?, treated_by=?, status=?, sap_notif=?, ot_number=?, sap_order=?, countermeasure=?,
              validated_by=CASE WHEN ?='' THEN NULL ELSE COALESCE(validated_by, ?) END,
              validated_at=CASE WHEN ?='' THEN NULL ELSE COALESCE(validated_at, ?) END, updated_at=? WHERE id=?""",
           (f["type"], f["anomaly_type"], e["id"], e["sga_id"], e["line_id"], f.get("organe", "").strip(), f["description"].strip(),
            photo, f.get("observed_by") or None, f.get("observed_at") or None, f.get("treated_by") or None, f["status"],
            notif or None, ot, ot or None, f.get("countermeasure", "").strip() or None,
            notif, g.user["id"], notif, now(), now(), tag_id))
        ex("INSERT INTO tag_history(tag_id,user_id,from_status,to_status,comment,at) VALUES(?,?,?,?,?,?)",
           (tag_id, g.user["id"], t["status"], f["status"], "TAG modifié par l'administrateur", now()))
        flash("%s modifié." % t["tag_code"], "success")
        return redirect(url_for("tag_detail", tag_id=tag_id))
    return render_template("tag_edit.html", t=t, equipment=equipment, users=active_users())


def tag_edit_owner(t):
    """Modification hors administrateur : contenu de l'étiquette seulement (statut, avis SAP, OT et traitement inchangés)."""
    equipment = form_equipment()   # machines des lignes de l'utilisateur (filtrées ensuite sur l'usine du TAG)
    users = active_users()
    locked = owner_type_locked(t)
    if request.method == "POST":
        f = request.form if locked else forced_form(request.form)
        e = next((x for x in equipment if str(x["id"]) == str(f.get("equipment_id"))), None)
        if e and e["plant_id"] != q("SELECT plant_id FROM lines WHERE id=?", (t["eq_line_id"],), one=True)["plant_id"]:
            e = None   # la machine reste dans l'usine du TAG
        new_type = t["type"] if locked else f.get("type")
        observer = _int(f.get("observed_by"))
        if new_type not in TAG_TYPE or f.get("anomaly_type") not in ANOMALY_TYPES or not e or not f.get("description", "").strip() \
                or observer not in [u["id"] for u in users]:
            flash("Type, type d'anomalie, machine, description et personne qui a découvert l'anomalie sont obligatoires.", "error")
            return redirect(url_for("tag_edit", tag_id=t["id"]))
        photo = t["photo"]
        if f.get("remove_photo"):
            photo = ""
        new_photo = save_photo(request.files.get("photo"))
        if new_photo:
            photo = new_photo
        if t["photo"] and t["photo"] != photo:
            drop_photo_files([t["photo"]])   # l'ancienne photo ne reste pas stockée pour rien
        ex("""UPDATE tags SET type=?, anomaly_type=?, equipment_id=?, sga_id=?, line_id=?, organe=?, description=?, photo=?,
              observed_by=?, observed_at=?, updated_at=? WHERE id=?""",
           (new_type, f["anomaly_type"], e["id"], e["sga_id"], e["line_id"], f.get("organe", "").strip(), f["description"].strip(),
            photo, observer, f.get("observed_at") or t["observed_at"], now(), t["id"]))
        ex("INSERT INTO tag_history(tag_id,user_id,from_status,to_status,comment,at) VALUES(?,?,?,?,?,?)",
           (t["id"], g.user["id"], t["status"], t["status"],
            "TAG modifié par son auteur" if t["created_by"] == g.user["id"] else "TAG modifié", now()))
        flash("%s modifié." % t["tag_code"], "success")
        return redirect(url_for("tag_detail", tag_id=t["id"]))
    plant_id = q("SELECT plant_id FROM lines WHERE id=?", (t["eq_line_id"],), one=True)["plant_id"]
    equipment = [x for x in equipment if x["plant_id"] == plant_id]
    return render_template("tag_edit.html", t=t, equipment=equipment, users=users, owner_mode=True, type_locked=locked,
                           is_author=t["created_by"] == g.user["id"])


def can_delete_tag(t):
    """Administrateur : tous les TAGs. « Supprimer tous les TAGs de ses usines » : tout TAG de son périmètre
    (déjà contrôlé par load_tag). « Supprimer ses TAGs » : seulement les TAGs que la personne a créés."""
    if is_admin() or can("tags_delete_all"):
        return True
    return can("tags_delete") and t["created_by"] is not None and t["created_by"] == g.user["id"]


app.jinja_env.globals["can_delete_tag"] = can_delete_tag


@app.route("/tags/<int:tag_id>/delete", methods=["POST"])
def tag_delete(tag_id):
    t = load_tag(tag_id)
    if not can_delete_tag(t):
        abort(403)
    for sql in ("UPDATE task_items SET tag_id=NULL WHERE tag_id=?", "UPDATE pdr_requests SET tag_id=NULL WHERE tag_id=?",
                "UPDATE checklists SET origin_tag_id=NULL WHERE origin_tag_id=?", "UPDATE countermeasures SET tag_id=NULL WHERE tag_id=?",
                "UPDATE sap_log SET tag_id=NULL WHERE tag_id=?", "DELETE FROM tag_history WHERE tag_id=?", "DELETE FROM tags WHERE id=?"):
        ex(sql, (tag_id,))
    if t["photo"]:
        try:
            os.remove(os.path.join(UPLOADS, t["photo"]))
        except OSError:
            pass
        pg_store.delete_file(t["photo"])
    app.logger.warning("TAG %s supprimé par %s (utilisateur %s)", t["tag_code"], g.user["username"], g.user["id"])
    flash("%s supprimé." % t["tag_code"], "success")
    return redirect(url_for("tags_board"))


# ---------------------------------------------------------------------------
# Checklists CILT (gestion), distribution des tâches et contre-mesures
# ---------------------------------------------------------------------------
def add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    y += d.year
    m += 1
    last = [31, 29 if (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1]
    return d.replace(year=y, month=m, day=min(d.day, last))


def freq_add(d, freq):
    unit, n = FREQ_STEP.get(freq, ("days", 7))
    return d + dt.timedelta(days=n) if unit == "days" else add_months(d, n)


def occurrences(freq, start, end, last_due):
    """Dates d'échéance d'une tâche dans la période [start, end] (une tâche en retard est reprise au début de la période)."""
    anchor = start
    if last_due:
        try:
            anchor = freq_add(dt.date.fromisoformat(last_due[:10]), freq)
        except ValueError:
            anchor = start
    d = max(anchor, start)
    out = []
    while d <= end:
        out.append(d)
        d = freq_add(d, freq)
    return out


def plan_bounds(kind, ref):
    if kind == "mois":
        start = ref.replace(day=1)
        return start, add_months(start, 1) - dt.timedelta(days=1)
    if kind == "annee":
        return ref.replace(month=1, day=1), ref.replace(month=12, day=31)
    start = ref - dt.timedelta(days=ref.weekday())
    return start, start + dt.timedelta(days=6)


def checklist_rows(where="1=1", args=(), since=None, until=None):
    since = since or (today() - dt.timedelta(days=30)).isoformat()
    until = until or today().isoformat()
    return q("""SELECT c.*, e.name eq_name, e.reference eq_ref, s.name sga_name, u.name user_name, u.role user_role,
               (SELECT GROUP_CONCAT(pu.name, ', ') FROM checklist_people cp JOIN users pu ON pu.id=cp.user_id WHERE cp.checklist_id=c.id) resp_names,
               (SELECT COUNT(*) FROM checklist_items i WHERE i.checklist_id=c.id) n_items,
               (SELECT SUM(duration_min) FROM checklist_items i WHERE i.checklist_id=c.id) total_min,
               (SELECT GROUP_CONCAT(DISTINCT i.frequency) FROM checklist_items i WHERE i.checklist_id=c.id) freqs,
               (SELECT GROUP_CONCAT(DISTINCT i.cil_type) FROM checklist_items i WHERE i.checklist_id=c.id) types,
               (SELECT COUNT(*) FROM countermeasures m WHERE m.checklist_id=c.id) n_cm,
               (SELECT COUNT(*) FROM tasks k WHERE k.checklist_id=c.id AND k.due_date>=? AND k.due_date<=? AND k.status IN ('Réalisée','Confirmée')) n_done,
               (SELECT COUNT(*) FROM tasks k WHERE k.checklist_id=c.id AND k.due_date>=? AND k.due_date<=?) n_planned,
               (SELECT COUNT(*) FROM tasks k WHERE k.checklist_id=c.id AND k.due_date>=? AND k.due_date<=? AND k.status='En cours') n_started
               FROM checklists c JOIN equipment e ON e.id=c.equipment_id LEFT JOIN sga s ON s.id=e.sga_id
               LEFT JOIN users u ON u.id=c.assigned_to WHERE """ + where, [since, until] * 3 + list(args))


@app.route("/checklists")
def checklists():
    clause, args = data_scope("e.line_id", "e.sga_id")
    f = page_filters(GEO_KEYS + ("real",) + PERIOD_KEYS)
    extra, ea = "", []
    for col, key in (("e.line_id IN (SELECT id FROM lines WHERE plant_id=?)", "plant"), ("e.line_id=?", "line"), ("e.sga_id=?", "sga"),
                     ("e.id=?", "equipment")):
        if f[key]:
            extra += " AND " + col; ea.append(f[key])
    p_from, p_to = period_range(f)
    rows = [dict(r) for r in checklist_rows(clause + extra + " ORDER BY c.active DESC, s.name, e.position, c.code", args + ea,
                                            since=(p_from or "0000-01-01") if (p_from or p_to) else None, until=p_to)]
    for r in rows:
        r["state"] = ("none" if not r["n_planned"] else "done" if r["n_done"] >= r["n_planned"]
                      else "progress" if (r["n_done"] or r["n_started"]) else "todo")
    if f["real"]:
        rows = [r for r in rows if r["state"] == f["real"]]
    uc, ua = users_scope("id")
    operators = q("SELECT * FROM users WHERE active=1 AND role='Opérateur' AND " + uc + " ORDER BY name", ua)
    return render_template("checklists.html", rows=rows, f=f, operators=operators, per_default=not (p_from or p_to), **filter_options(f))


def item_rows_from_form(f):
    rows, errors = [], []
    ids, texts = f.getlist("item_id"), f.getlist("item_text")
    organes, types, tools = f.getlist("item_organe"), f.getlist("item_type"), f.getlist("item_tooling")
    durs, freqs = f.getlist("item_duration"), f.getlist("item_frequency")
    docs = f.getlist("item_doc")
    expected = f.getlist("item_expected")
    nb = f.getlist("item_people")
    for i, txt in enumerate(texts):
        txt = (txt or "").strip()
        if not txt:
            continue
        typ = types[i] if i < len(types) else ""
        fq = freqs[i] if i < len(freqs) else ""
        try:
            dur = max(1, int(durs[i]))
        except (ValueError, IndexError):
            dur = None
        if typ not in CIL or fq not in FREQUENCIES or not dur:
            errors.append("Tâche « %s » : type, temps de réalisation et fréquence sont obligatoires." % txt[:40])
        rows.append({"id": ids[i] if i < len(ids) else "", "text": txt, "organe": (organes[i] if i < len(organes) else "").strip(),
                     "cil_type": typ, "tooling": (tools[i] if i < len(tools) else "").strip(), "duration_min": dur, "frequency": fq,
                     "doc_id": _int(docs[i]) if i < len(docs) else None,
                     "expected": (expected[i] if i < len(expected) else "").strip(),
                     "people": max(1, min(50, _int(nb[i]) or 1)) if i < len(nb) else 1})
    if not rows:
        errors.append("Ajoutez au moins une tâche.")
    return rows, errors


def save_items(cid, rows):
    keep = []
    cl = q("SELECT equipment_id FROM checklists WHERE id=?", (cid,), one=True)
    ok_docs = {r["id"] for r in q("SELECT id FROM documents WHERE equipment_id=?", (cl["equipment_id"] if cl else 0,))}
    for pos, r in enumerate(rows, 1):
        doc = r.get("doc_id") if r.get("doc_id") in ok_docs else None
        vals = (pos, r["text"], r["organe"], r["cil_type"], r["tooling"], r["duration_min"], r["frequency"], doc, r.get("expected") or "",
                r.get("people") or 1)
        if r["id"] and q("SELECT 1 FROM checklist_items WHERE id=? AND checklist_id=?", (r["id"], cid), one=True):
            ex("UPDATE checklist_items SET position=?, text=?, organe=?, cil_type=?, tooling=?, duration_min=?, frequency=?, doc_id=?, expected=?, "
               "people=? WHERE id=?", vals + (r["id"],))
            keep.append(int(r["id"]))
        else:
            keep.append(ex("INSERT INTO checklist_items(position,text,organe,cil_type,tooling,duration_min,frequency,doc_id,expected,people,"
                           "checklist_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)", vals + (cid,)))
    clause, args = in_clause("id", keep)
    ex("DELETE FROM checklist_items WHERE checklist_id=? AND NOT (" + clause + ")", [cid] + args)


def form_equipment():
    """Machines proposées dans les formulaires : celles des lignes de l'utilisateur."""
    lc, la = in_clause("e.line_id", allowed_line_ids())
    return q("SELECT e.*, s.name sga_name, l.name line_name, l.plant_id, p.name plant_name FROM equipment e "
             "LEFT JOIN sga s ON s.id=e.sga_id JOIN lines l ON l.id=e.line_id JOIN plants p ON p.id=l.plant_id WHERE " + lc +
             " ORDER BY p.name, l.name, e.position", la)


def form_people(with_sgas=True):
    uc, ua = users_scope("u.id")
    return q("SELECT u.*, " + ("(SELECT GROUP_CONCAT(s.name, ', ') FROM user_sga us JOIN sga s ON s.id=us.sga_id WHERE us.user_id=u.id)"
                                 if with_sgas else "''") + " sgas FROM users u WHERE u.active=1 AND u.role IN ('Opérateur','Technicien','Leader SGA') AND "
             + uc + " ORDER BY u.role, u.name", ua)


def people_links(uids):
    """Rattachements des personnes : SGA, lignes (choisies ou de leurs SGA) et usines."""
    out = {u: {"sgas": set(), "sga_lines": set(), "lines": set(), "lplants": set(), "plants": set()} for u in uids}
    if not uids:
        return out
    uc, ua = in_clause("x.user_id", list(uids))
    for r in q("SELECT x.user_id, s.id, s.line_id FROM user_sga x JOIN sga s ON s.id=x.sga_id WHERE " + uc, ua):
        out[r["user_id"]]["sgas"].add(r["id"]); out[r["user_id"]]["sga_lines"].add(r["line_id"])
    for r in q("SELECT x.user_id, l.id, l.plant_id FROM user_lines x JOIN lines l ON l.id=x.line_id WHERE " + uc, ua):
        out[r["user_id"]]["lines"].add(r["id"]); out[r["user_id"]]["lplants"].add(r["plant_id"])
    for r in q("SELECT x.user_id, x.plant_id FROM user_plants x WHERE " + uc, ua):
        out[r["user_id"]]["plants"].add(r["plant_id"])
    return out


app.jinja_env.globals["people_links"] = people_links


def person_fits(link, eq):
    """Un opérateur est proposé pour une machine s'il est rattaché à sa SGA ; sans SGA (personne ou machine),
    il suffit d'être rattaché à la ligne. Même règle que le filtre du formulaire (JavaScript)."""
    line_ok = eq["line_id"] in link["lines"] or (eq["plant_id"] not in link["lplants"] and eq["plant_id"] in link["plants"])
    if eq["sga_id"]:
        return eq["sga_id"] in link["sgas"] or (not link["sgas"] and line_ok)
    return line_ok or eq["line_id"] in link["sga_lines"]


def checklist_form(cl=None):
    equipment = form_equipment()
    users = form_people()
    links = people_links([u["id"] for u in users])
    if request.method == "POST":
        f = request.form
        rows, errors = item_rows_from_form(f)
        if not f.get("name") or not f.get("equipment_id"):
            errors.insert(0, "Le nom de la checklist et la machine sont obligatoires.")
        elif _int(f.get("equipment_id")) not in [e["id"] for e in equipment]:
            errors.insert(0, "Machine hors de votre périmètre.")
        resp = []
        for x in f.getlist("responsibles"):
            uid = _int(x)
            if uid and uid not in resp:
                resp.append(uid)
        if any(uid not in [u["id"] for u in users] for uid in resp):
            errors.append("Personne hors de votre périmètre.")
        eq_row = next((e for e in equipment if e["id"] == _int(f.get("equipment_id"))), None)
        if eq_row:
            resp = [uid for uid in resp if uid in links and person_fits(links[uid], eq_row)]
        if errors:
            for er in errors:
                flash(er, "error")
            return render_template("checklist_form.html", cl=cl, v=f, items=rows, equipment=equipment, users=users, resp_ids=resp,
                                   links=links)
        vals = (f["name"].strip(), f["equipment_id"], f.get("machine_state", ""), max([r.get("people") or 1 for r in rows] or [1]),
                (f.get("sop_url") or (cl["sop_url"] if cl else "") or "").strip(),
                f.get("activity_type", "AM"), resp[0] if resp else None, 1 if f.get("active", "1") == "1" else 0)
        if cl:
            ex("UPDATE checklists SET name=?, equipment_id=?, machine_state=?, people=?, sop_url=?, activity_type=?, assigned_to=?, active=? "
               "WHERE id=?", vals + (cl["id"],))
            cid = cl["id"]
        else:
            n = q("SELECT COUNT(*)+1 n FROM checklists WHERE code LIKE 'CILT-%'", one=True)["n"]
            cid = ex("INSERT INTO checklists(name,equipment_id,machine_state,people,sop_url,activity_type,assigned_to,active,code,created_at) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?)", vals + ("CILT-%03d" % n, now()))
        save_items(cid, rows)
        set_cl_people(cid, resp)
        cm_id = f.get("from_cm")
        if cm_id:
            ex("UPDATE countermeasures SET status='Intégrée CIL', cm_action='CIL', checklist_id=?, integrated_at=?, integrated_by=? WHERE id=?",
               (cid, now(), g.user["id"], cm_id))
        flash("Checklist enregistrée. Ses tâches seront distribuées depuis « Distribution des tâches ».", "success")
        return redirect(url_for("checklists"))
    v = dict(cl) if cl else {"people": 1, "activity_type": "AM", "active": 1, "equipment_id": request.args.get("equipment_id", "")}
    items = [dict(i) for i in q("SELECT * FROM checklist_items WHERE checklist_id=? ORDER BY position", (cl["id"],))] if cl else []
    return render_template("checklist_form.html", cl=cl, v=v, items=items, equipment=equipment, users=users,
                           resp_ids=cl_people(cl["id"]) if cl else [], links=links)


def cl_people(cid):
    """Responsables d'une checklist (ordre d'ajout)."""
    return [r["user_id"] for r in q("SELECT user_id FROM checklist_people WHERE checklist_id=? ORDER BY rowid", (cid,))]


app.jinja_env.globals["cl_people"] = cl_people


def set_cl_people(cid, uids):
    ex("DELETE FROM checklist_people WHERE checklist_id=?", (cid,))
    for uid in uids:
        ex("INSERT OR IGNORE INTO checklist_people(checklist_id, user_id) VALUES(?,?)", (cid, uid))


@app.route("/checklists/new", methods=["GET", "POST"])
@require("checklists_manage")
def checklist_new():
    return checklist_form()


def load_checklist(cid):
    cl = q("SELECT c.*, e.line_id eq_line_id FROM checklists c JOIN equipment e ON e.id=c.equipment_id WHERE c.id=?", (cid,), one=True) or abort(404)
    ensure_line(cl["eq_line_id"])
    return cl


@app.route("/checklists/<int:cid>/edit", methods=["GET", "POST"])
@require("checklists_manage")
def checklist_edit(cid):
    cl = load_checklist(cid)
    return checklist_form(cl)


@app.route("/checklists/<int:cid>/transfer", methods=["POST"])
@require("checklists_manage")
def checklist_transfer(cid):
    cl = load_checklist(cid)
    assignee = request.form.get("assigned_to") or cl["assigned_to"]
    ex("UPDATE checklists SET transferred=1, transfer_date=?, activity_type='AM', assigned_to=? WHERE id=?",
       (today().isoformat(), assignee, cid))
    ex("UPDATE checklist_items SET last_assignee=? WHERE checklist_id=?", (assignee, cid))
    if assignee:
        set_cl_people(cid, [_int(assignee)])
    flash("Activité transférée de RCM vers AM.", "success")
    return redirect(url_for("checklists"))


@app.route("/checklists/<int:cid>/history")
def checklist_history(cid):
    cl = q("SELECT c.*, e.name eq_name, e.line_id eq_line_id FROM checklists c JOIN equipment e ON e.id=c.equipment_id WHERE c.id=?", (cid,), one=True) or abort(404)
    ensure_line(cl["eq_line_id"])
    rows = task_rows("k.checklist_id=? ORDER BY k.due_date DESC", (cid,))
    items = q("SELECT * FROM checklist_items WHERE checklist_id=? ORDER BY position", (cid,))
    return render_template("checklist_history.html", cl=cl, rows=rows, items=items)


@app.route("/api/organes")
def api_organes():
    """Organes de la machine : référentiel (liste déroulante). À défaut, organes déjà saisis sur cette machine."""
    eid = request.args.get("equipment_id", 0)
    e = q("SELECT line_id FROM equipment WHERE id=?", (eid,), one=True)
    if not e or not line_allowed(e["line_id"]):
        return jsonify([])
    ref = q("SELECT code, name FROM organes WHERE equipment_id=? AND active=1 ORDER BY position, name", (eid,))
    if ref:
        return jsonify([organe_label(o) for o in ref])
    rows = q("""SELECT organe FROM (SELECT organe FROM tags WHERE equipment_id=? UNION SELECT i.organe FROM checklist_items i
               JOIN checklists c ON c.id=i.checklist_id WHERE c.equipment_id=? UNION SELECT organe FROM countermeasures WHERE equipment_id=?)
               WHERE organe IS NOT NULL AND organe!='' ORDER BY organe""", (eid, eid, eid))
    return jsonify([r["organe"] for r in rows])


# --- Distribution des tâches (administrateur) ------------------------------
def planning_rows(kind, start, end):
    freqs = PLAN_PERIODS[kind][1]
    clause, fargs = in_clause("i.frequency", freqs)
    lc, la = in_clause("e.line_id", allowed_line_ids())
    items = q("""SELECT i.*, c.name cl_name, c.code cl_code, c.assigned_to cl_assignee, c.equipment_id, e.name eq_name, e.reference eq_ref,
                 s.name sga_name FROM checklist_items i JOIN checklists c ON c.id=i.checklist_id JOIN equipment e ON e.id=c.equipment_id
                 LEFT JOIN sga s ON s.id=e.sga_id WHERE c.active=1 AND """ + clause + " AND " + lc +
              " ORDER BY s.name, e.position, c.code, i.position", fargs + la)
    out = []
    for it in items:
        # une tâche quotidienne n'est pas créée pour les jours déjà passés de la période
        s0 = max(start, today()) if it["frequency"] == "Quotidienne" and start <= today() <= end else start
        dates = occurrences(it["frequency"], s0, end, it["last_due"])
        if dates:
            out.append({"i": it, "dates": dates, "assignee": it["last_assignee"] or it["cl_assignee"]})
    resp = {}
    for r in out:
        cid = r["i"]["checklist_id"]
        if cid not in resp:
            resp[cid] = q("SELECT u.id, u.name FROM checklist_people cp JOIN users u ON u.id=cp.user_id WHERE cp.checklist_id=? AND u.active=1 "
                          "ORDER BY cp.rowid", (cid,))
        r["resp"] = resp[cid]
    return out


def auto_assign(rows, allowed):
    """Répartit au hasard, mais équitablement, les tâches dues de chaque checklist entre ses responsables.
    Chaque occurrence (tâche, date) va à la personne la moins chargée ce jour-là puis sur la période (en minutes) ;
    à égalité, le hasard décide. Renvoie {(item_id, date): user_id} et le nombre de tâches sans responsable."""
    import random
    plan, skipped, by_cl = {}, 0, {}
    for r in rows:
        by_cl.setdefault(r["i"]["checklist_id"], []).append(r)
    for cid, rs in by_cl.items():
        people = [p["id"] for p in rs[0]["resp"] if p["id"] in allowed]
        if not people:
            skipped += len(rs)
            continue
        occ = [(r["i"], d) for r in rs for d in r["dates"]]
        random.shuffle(occ)
        occ.sort(key=lambda o: -(o[0]["duration_min"] or 1))
        total = {p: 0 for p in people}
        daily = {}
        tie = {p: random.random() for p in people}
        for it, d in occ:
            who = min(people, key=lambda p: (daily.get((p, d), 0), total[p], tie[p]))
            m = it["duration_min"] or 1
            daily[(who, d)] = daily.get((who, d), 0) + m
            total[who] += m
            plan[(it["id"], d)] = who
    return plan, skipped


@app.route("/planning", methods=["GET", "POST"])
@require("checklists_manage")
def planning():
    kind = request.values.get("period", "semaine")
    if kind not in PLAN_PERIODS:
        kind = "semaine"
    try:
        ref = dt.date.fromisoformat(request.values.get("date", ""))
    except ValueError:
        ref = today()
    start, end = plan_bounds(kind, ref)
    if request.method == "POST":
        selected = set(request.form.getlist("sel"))
        uc, ua = users_scope("id")
        allowed_people = {r["id"] for r in q("SELECT id FROM users WHERE active=1 AND " + uc, ua)}
        groups = {}
        missing = 0
        rows = [r for r in planning_rows(kind, start, end) if str(r["i"]["id"]) in selected]
        auto = request.form.get("auto") == "1"
        plan, skipped = auto_assign(rows, allowed_people) if auto else ({}, 0)
        for r in rows:
            it = r["i"]
            if auto:
                whos = [plan.get((it["id"], d)) for d in r["dates"]]
                if not all(whos):
                    continue
            else:
                who = request.form.get("assignee_%d" % it["id"])
                if who and _int(who) not in allowed_people:
                    who = None
                if not who:
                    missing += 1
                    continue
                whos = [int(who)] * len(r["dates"])
            for d, who in zip(r["dates"], whos):
                groups.setdefault((it["checklist_id"], who, d), []).append(it)
            ex("UPDATE checklist_items SET last_due=?, last_assignee=? WHERE id=?", (r["dates"][-1].isoformat(), whos[-1], it["id"]))
        if skipped:
            flash("%d tâche(s) non distribuée(s) : leur checklist n'a pas de responsable." % skipped, "error")
        for (cid, who, d), its in sorted(groups.items(), key=lambda kv: (kv[0][2], kv[0][0])):
            tid = ex("INSERT INTO tasks(checklist_id,assigned_to,due_date,status) VALUES(?,?,?, 'À réaliser')", (cid, who, d.isoformat()))
            for pos, it in enumerate(its, 1):
                ex("""INSERT INTO task_items(task_id,position,text,checklist_item_id,organe,cil_type,tooling,duration_min,frequency,expected,people)
                      VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (tid, pos, it["text"], it["id"], it["organe"], it["cil_type"], it["tooling"],
                                                         it["duration_min"], it["frequency"], it["expected"], it["people"] or 1))
        if missing:
            flash("%d tâche(s) non distribuée(s) : choisissez la personne concernée." % missing, "error")
        flash("%d ordre(s) de travail distribué(s) pour la période du %s au %s." % (len(groups), start.strftime("%d/%m/%Y"),
                                                                                  end.strftime("%d/%m/%Y")), "success")
        return redirect(url_for("planning", period=kind, date=ref.isoformat()))
    rows = planning_rows(kind, start, end)
    uc, ua = users_scope("u.id")
    people = q("""SELECT u.*, (SELECT GROUP_CONCAT(s.name, ', ') FROM user_sga us JOIN sga s ON s.id=us.sga_id WHERE us.user_id=u.id) sgas
                  FROM users u WHERE u.active=1 AND u.role IN ('Opérateur','Technicien','Leader SGA','Chef d''équipe Production',
                  'Chef d''équipe Maintenance') AND """ + uc + " ORDER BY u.role, u.name", ua)
    lc, la = in_clause("e.line_id", allowed_line_ids())
    done = task_rows("k.due_date>=? AND k.due_date<=? AND " + lc + " ORDER BY k.due_date, u.name", [start.isoformat(), end.isoformat()] + la)
    prev_ref = start - dt.timedelta(days=1)
    next_ref = end + dt.timedelta(days=1)
    return render_template("planning.html", kind=kind, rows=rows, people=people, done=done, start=start, end=end,
                           ref=ref, prev_ref=prev_ref, next_ref=next_ref, periods=PLAN_PERIODS)


@app.route("/planning/task/<int:task_id>/cancel", methods=["POST"])
@require("checklists_manage")
def planning_cancel(task_id):
    t = q("SELECT k.*, e.line_id eq_line_id FROM tasks k JOIN checklists c ON c.id=k.checklist_id JOIN equipment e ON e.id=c.equipment_id "
          "WHERE k.id=?", (task_id,), one=True) or abort(404)
    ensure_line(t["eq_line_id"])
    started = q("SELECT COUNT(*) n FROM task_items WHERE task_id=? AND ok IS NOT NULL", (task_id,), one=True)["n"]
    if t["status"] != "À réaliser" or started:
        flash("Cet ordre de travail est déjà commencé : il ne peut plus être annulé.", "error")
    else:
        item_ids = [r["checklist_item_id"] for r in q("SELECT checklist_item_id FROM task_items WHERE task_id=?", (task_id,)) if r["checklist_item_id"]]
        ex("DELETE FROM tasks WHERE id=?", (task_id,))
        for iid in item_ids:
            last = q("SELECT MAX(k.due_date) d FROM task_items ti JOIN tasks k ON k.id=ti.task_id WHERE ti.checklist_item_id=?", (iid,), one=True)
            ex("UPDATE checklist_items SET last_due=? WHERE id=?", (last["d"] if last else None, iid))
        flash("Ordre de travail annulé : ses tâches redeviennent à distribuer.", "success")
    return redirect(request.referrer or url_for("planning"))


# --- Contre-mesures --------------------------------------------------------
@app.route("/checklists/<int:cid>/delete", methods=["POST"])
def checklist_delete(cid):
    """Administrateur : supprime une checklist avec ses tâches et leur historique d'exécution.
    Les TAGs lancés depuis ses tâches sont conservés ; ses contre-mesures intégrées repassent « À intégrer »."""
    if not is_admin():
        abort(403)
    cl = load_checklist(cid)
    db().execute("DELETE FROM task_items WHERE task_id IN (SELECT id FROM tasks WHERE checklist_id=?)", (cid,))
    db().execute("DELETE FROM tasks WHERE checklist_id=?", (cid,))
    db().execute("DELETE FROM checklist_items WHERE checklist_id=?", (cid,))
    db().execute("UPDATE countermeasures SET checklist_id=NULL, status='À intégrer', cm_action=NULL, integrated_at=NULL, integrated_by=NULL "
                 "WHERE checklist_id=?", (cid,))
    db().execute("DELETE FROM checklists WHERE id=?", (cid,))
    db().commit()
    flash("Checklist %s supprimée." % cl["code"], "success")
    return redirect(url_for("checklists"))


@app.route("/countermeasures/<int:mid>/delete", methods=["POST"])
def countermeasure_delete(mid):
    """Administrateur : supprime une contre-mesure. Le TAG est conservé ; les tâches déjà intégrées dans une checklist y restent."""
    if not is_admin():
        abort(403)
    m = q("SELECT m.*, e.line_id eq_line_id FROM countermeasures m JOIN equipment e ON e.id=m.equipment_id WHERE m.id=?",
          (mid,), one=True) or abort(404)
    ensure_line(m["eq_line_id"])
    ex("DELETE FROM countermeasures WHERE id=?", (mid,))
    flash("Contre-mesure supprimée.", "success")
    return redirect(url_for("countermeasures"))


CM_STATUSES = ["À intégrer", "Intégrée CIL", "Intégrée PMP", "Réalisée", "Sensibilisée"]
CM_REAL = {"À intégrer": "todo", "Intégrée PMP": "progress", "Intégrée CIL": "done", "Réalisée": "done", "Sensibilisée": "done"}


@app.route("/countermeasures")
def countermeasures():
    f = page_filters(GEO_KEYS + ("cm_status", "real") + PERIOD_KEYS, defaults={"cm_status": "À intégrer"})
    st = f["cm_status"]
    clause, args = data_scope("e.line_id", "e.sga_id")
    for col, key in (("e.line_id IN (SELECT id FROM lines WHERE plant_id=?)", "plant"), ("e.line_id=?", "line"), ("e.sga_id=?", "sga"),
                     ("e.id=?", "equipment")):
        if f[key]:
            clause += " AND " + col; args = args + [f[key]]
    ps, pa = period_sql("m.created_at", f)
    clause += ps; args = args + pa
    if f["real"] in ("todo", "progress", "done"):
        sts = [k for k, v in CM_REAL.items() if v == f["real"]]
        clause += " AND m.status IN (%s)" % ",".join("?" * len(sts)); args = args + sts
    extra, ea = "", []
    if st in CM_STATUSES:
        extra, ea = " AND m.status=?", [st]
    rows = q("""SELECT m.*, t.tag_code, t.type tag_type, e.name eq_name, e.reference eq_ref, s.name sga_name, c.code cl_code, c.name cl_name,
               u.name author, ow.name owner_name FROM countermeasures m JOIN equipment e ON e.id=m.equipment_id LEFT JOIN sga s ON s.id=e.sga_id
               LEFT JOIN tags t ON t.id=m.tag_id LEFT JOIN checklists c ON c.id=m.checklist_id LEFT JOIN users u ON u.id=m.created_by
               LEFT JOIN users ow ON ow.id=m.action_owner
               WHERE """ + clause + extra + " ORDER BY m.created_at DESC", args + ea)
    counts = {r["status"]: r["n"] for r in q("SELECT m.status, COUNT(*) n FROM countermeasures m JOIN equipment e ON e.id=m.equipment_id "
                                             "WHERE " + clause + " GROUP BY m.status", args)}
    return render_template("countermeasures.html", rows=rows, st=st, counts=counts, f=f, statuses=CM_STATUSES,
                           people=active_users(), **filter_options(f))


def load_cm(mid):
    m = q("SELECT m.*, e.line_id eq_line_id FROM countermeasures m JOIN equipment e ON e.id=m.equipment_id WHERE m.id=?", (mid,), one=True) or abort(404)
    ensure_line(m["eq_line_id"])
    return m


@app.route("/countermeasures/<int:mid>/action", methods=["POST"])
@require("checklists_manage")
def countermeasure_action(mid):
    """Suites d'une contre-mesure : intégration au PMP, action RCM (ordre PM02 + responsable), sensibilisation (responsable)."""
    m = load_cm(mid)
    kind = request.form.get("kind")
    if m["status"] != "À intégrer":
        flash("Cette contre-mesure a déjà été traitée.", "error")
        return redirect(url_for("countermeasures"))
    owner = _int(request.form.get("owner"))
    people = {u["id"]: u["name"] for u in active_users()}
    if kind in ("RCM", "SENS") and owner not in people:
        flash("Choisissez le responsable.", "error")
        return redirect(url_for("countermeasures"))
    if kind == "PMP":
        ex("UPDATE countermeasures SET status='Intégrée PMP', cm_action='PMP', action_at=?, action_by=? WHERE id=?", (now(), g.user["id"], mid))
        flash("L'action est ajoutée au PMP dédié.", "success")
    elif kind == "RCM":
        order = (request.form.get("pm02") or "").strip()
        if not order:
            flash("Saisissez le numéro de l'ordre PM02.", "error")
            return redirect(url_for("countermeasures"))
        ex("UPDATE countermeasures SET status='Réalisée', cm_action='RCM', pm02_order=?, action_owner=?, action_at=?, action_by=? WHERE id=?",
           (order[:40], owner, now(), g.user["id"], mid))
        flash("La tâche est réalisée (ordre PM02 %s, responsable : %s)." % (order[:40], people[owner]), "success")
    elif kind == "SENS":
        ex("UPDATE countermeasures SET status='Sensibilisée', cm_action='SENS', action_owner=?, action_at=?, action_by=? WHERE id=?",
           (owner, now(), g.user["id"], mid))
        flash("La sensibilisation est réalisée par %s." % people[owner], "success")
    else:
        abort(400)
    return redirect(url_for("countermeasures"))


@app.route("/countermeasures/<int:mid>/integrate", methods=["GET", "POST"])
@require("checklists_manage")
def countermeasure_integrate(mid):
    m = q("""SELECT m.*, t.tag_code, e.name eq_name, e.reference eq_ref, e.line_id eq_line_id FROM countermeasures m
             JOIN equipment e ON e.id=m.equipment_id LEFT JOIN tags t ON t.id=m.tag_id WHERE m.id=?""", (mid,), one=True) or abort(404)
    ensure_line(m["eq_line_id"])
    cls = q("SELECT * FROM checklists WHERE equipment_id=? AND active=1 ORDER BY code", (m["equipment_id"],))
    target = request.values.get("checklist_id", "")
    tasks = [x for x in (m["tasks"] or m["countermeasure"]).splitlines() if x.strip()]
    per = max(1, round((m["duration_min"] or 10) / max(1, len(tasks))))
    new_items = [{"id": "", "text": x.strip(), "organe": m["organe"] or "", "cil_type": m["cil_type"] or "I", "tooling": m["tooling"] or "",
                  "duration_min": per, "frequency": m["frequency"] or "Hebdomadaire", "people": m["people"] or 1} for x in tasks]
    if request.method == "GET" and target == "":
        return render_template("countermeasure_integrate.html", m=m, cls=cls)
    if request.method == "POST":
        cl = None if target == "new" else (q("SELECT * FROM checklists WHERE id=? AND equipment_id=?", (target, m["equipment_id"]), one=True) or abort(404))
        return checklist_form(cl)
    if target == "new":
        v = {"name": "CILT %s" % (m["eq_name"] or ""), "equipment_id": m["equipment_id"], "machine_state": m["machine_state"],
             "people": m["people"] or 1, "sop_url": m["sop_url"], "activity_type": m["activity_type"] or "AM", "active": 1, "from_cm": mid}
        return render_template("checklist_form.html", cl=None, v=v, items=new_items, cm=m,
                               equipment=form_equipment(), users=form_people(False))
    cl = q("SELECT * FROM checklists WHERE id=? AND equipment_id=?", (target, m["equipment_id"]), one=True) or abort(404)
    items = [dict(i) for i in q("SELECT * FROM checklist_items WHERE checklist_id=? ORDER BY position", (cl["id"],))] + new_items
    v = dict(cl)
    v["from_cm"] = mid
    return render_template("checklist_form.html", cl=cl, v=v, items=items, cm=m,
                           equipment=form_equipment(), users=form_people(False))


# ---------------------------------------------------------------------------
# Documentation
# ---------------------------------------------------------------------------
@app.route("/documentation")
def documentation():
    eq_id = request.args.get("equipment", "")
    plants = scoped_plants()
    tree = []
    for p in plants:
        lines = []
        for l in q("SELECT * FROM lines WHERE plant_id=? ORDER BY name", (p["id"],)):
            if not line_allowed(l["id"]):
                continue
            sgas = []
            for s in q("SELECT * FROM sga WHERE line_id=? ORDER BY name", (l["id"],)):
                sgas.append({"s": s, "eq": q("SELECT * FROM equipment WHERE sga_id=? ORDER BY position", (s["id"],))})
            orphans = q("SELECT * FROM equipment WHERE line_id=? AND sga_id IS NULL ORDER BY position", (l["id"],))
            lines.append({"l": l, "sgas": sgas, "orphans": orphans})
        tree.append({"p": p, "lines": lines})
    eq = None
    docs = []
    if eq_id:
        eq = q("SELECT e.*, s.name sga_name, l.name line_name, p.name plant_name FROM equipment e LEFT JOIN sga s ON s.id=e.sga_id "
               "JOIN lines l ON l.id=e.line_id JOIN plants p ON p.id=l.plant_id WHERE e.id=?", (eq_id,), one=True)
        if eq:
            ensure_line(eq["line_id"])
        docs = q("SELECT * FROM documents WHERE equipment_id=? ORDER BY doc_type, title", (eq_id,))
        cls = q("SELECT * FROM checklists WHERE equipment_id=? AND active=1 ORDER BY code", (eq_id,))
    else:
        cls = []
    dtype = request.args.get("type", "")
    return render_template("documentation.html", tree=tree, eq=eq, docs=docs, cls=cls, dtype=dtype,
                           all_equipment=form_equipment())


DOC_MAX_MB = int(os.environ.get("DOC_MAX_MB", "15"))   # taille maximale d'un PDF envoyé


def doc_href(d):
    """Lien d'ouverture d'un document : le PDF stocké dans l'application, sinon le lien externe."""
    if not d:
        return ""
    if d["file"]:
        return url_for("doc_file", doc_id=d["id"])
    return d["url"] or ""


app.jinja_env.globals["doc_href"] = doc_href


def form_docs(equipment):
    """Documents (SOP, OPL, fiches techniques) des machines proposées dans un formulaire."""
    ec, ea = in_clause("equipment_id", [e["id"] for e in equipment])
    return q("SELECT id, equipment_id, title, doc_type FROM documents WHERE " + ec + " ORDER BY doc_type, title", ea)


app.jinja_env.globals["form_docs"] = form_docs


def save_pdf(file):
    """Enregistre un PDF envoyé (disque + PostgreSQL). Renvoie (nom, taille) ou (None, message d'erreur)."""
    if not (file and file.filename):
        return None, ""
    if os.path.splitext(file.filename)[1].lower() != ".pdf":
        return None, "Le fichier doit être un PDF."
    data = file.read()
    if not data.startswith(b"%PDF"):
        return None, "Le fichier doit être un PDF."
    if len(data) > DOC_MAX_MB * 1024 * 1024:
        return None, "PDF trop lourd (%d Mo maximum)." % DOC_MAX_MB
    name = secure_filename("doc_%s_%s.pdf" % (dt.datetime.now().strftime("%Y%m%d%H%M%S%f"), g.user["id"]))
    path = os.path.join(UPLOADS, name)
    with open(path, "wb") as fh:
        fh.write(data)
    pg_store.save_file(name, path)
    return name, len(data)


@app.route("/documentation/add", methods=["POST"])
@require("docs_manage")
def doc_add():
    f = request.form
    e = q("SELECT line_id FROM equipment WHERE id=?", (f.get("equipment_id") or 0,), one=True)
    if not f.get("equipment_id") or not f.get("title"):
        flash("Équipement et titre obligatoires.", "error")
    elif not e or not line_allowed(e["line_id"]):
        abort(404)
    else:
        name, size = save_pdf(request.files.get("pdf"))
        url = (f.get("url") or "").strip()
        if name is None and size:
            flash(size, "error")
        elif not name and not url:
            flash("Choisissez le fichier PDF à télécharger.", "error")
        else:
            ex("INSERT INTO documents(equipment_id,title,doc_type,version,owner,url,file,size,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
               (f["equipment_id"], f["title"], f.get("doc_type", "SOP"), f.get("version", "1.0"), f.get("owner", ""),
                "" if name else url, name, size if name else None, now()))
            flash("Document ajouté.", "success")
    return redirect(url_for("documentation", equipment=f.get("equipment_id", "")))


@app.route("/documentation/<int:doc_id>/pdf")
def doc_file(doc_id):
    d = q("SELECT d.*, e.line_id eq_line_id FROM documents d JOIN equipment e ON e.id=d.equipment_id WHERE d.id=?", (doc_id,), one=True) or abort(404)
    ensure_line(d["eq_line_id"])
    if not d["file"]:
        abort(404)
    path = os.path.join(UPLOADS, os.path.basename(d["file"]))
    if not os.path.exists(path) and pg_store.enabled():
        data = pg_store.read_file(d["file"])
        if data:
            with open(path, "wb") as fh:
                fh.write(data)
    if not os.path.exists(path):
        abort(404)
    title = secure_filename(d["title"]) or "document"
    return send_file(path, mimetype="application/pdf", as_attachment=False, download_name=title + ".pdf")


@app.route("/documentation/<int:doc_id>/delete", methods=["POST"])
@require("docs_manage")
def doc_delete(doc_id):
    d = q("SELECT d.*, e.line_id eq_line_id FROM documents d JOIN equipment e ON e.id=d.equipment_id WHERE d.id=?", (doc_id,), one=True) or abort(404)
    ensure_line(d["eq_line_id"])
    ex("UPDATE checklist_items SET doc_id=NULL WHERE doc_id=?", (doc_id,))
    ex("DELETE FROM documents WHERE id=?", (doc_id,))
    if d["file"]:
        drop_photo_files([d["file"]])
    flash("Document supprimé.", "success")
    return redirect(url_for("documentation", equipment=d["equipment_id"]))


# ---------------------------------------------------------------------------
# Synoptique
# ---------------------------------------------------------------------------
@app.route("/synoptic")
def synoptic():
    f = page_filters(("plant", "line") + PERIOD_KEYS)
    lines = [l for l in scoped_lines() if not f["plant"] or str(l["plant_id"]) == f["plant"]]
    line_id = f["line"] or (str(lines[0]["id"]) if lines else "")
    f["line"] = line_id
    eqs = q("SELECT e.*, s.name sga_name FROM equipment e LEFT JOIN sga s ON s.id=e.sga_id WHERE e.line_id=? ORDER BY e.position", (line_id or 0,))
    ps, pa = period_sql("COALESCE(observed_at, created_at)", f)
    data = []
    for e in eqs:
        tags = q("SELECT type, status FROM tags WHERE equipment_id=? AND status IN ('Nouveau','En cours')" + ps, [e["id"]] + pa)
        counts = {tt["key"]: sum(1 for t in tags if t["type"] == tt["key"]) for tt in TAG_TYPES}
        worst = "SAFETY" if counts["SAFETY"] else ("RCM" if counts["RCM"] else ("AM" if counts["AM"] else None))
        data.append({"e": e, "counts": counts, "worst": worst, "total": len(tags)})
    sel = next((l for l in lines if str(l["id"]) == str(line_id)), None)
    return render_template("synoptic.html", lines=lines, line_id=str(line_id), data=data, sel=sel, f=f, plants=scoped_plants())


# ---------------------------------------------------------------------------
# Tableau SGA
# ---------------------------------------------------------------------------
def sga_board_data(sga_id):
    s = q("SELECT s.*, l.name line_name, p.name plant_name FROM sga s JOIN lines l ON l.id=s.line_id JOIN plants p ON p.id=l.plant_id WHERE s.id=?",
          (sga_id,), one=True)
    if not s:
        abort(404)
    ensure_line(s["line_id"])
    b = q("SELECT b.*, u.name updated_name FROM sga_board b LEFT JOIN users u ON u.id=b.updated_by WHERE b.sga_id=?", (sga_id,), one=True)
    eqs = q("SELECT * FROM equipment WHERE sga_id=? ORDER BY position", (sga_id,))
    eq_ids = [e["id"] for e in eqs]
    ec, ea = in_clause("equipment_id", eq_ids)
    members = q("SELECT u.* FROM users u JOIN user_sga us ON us.user_id=u.id WHERE us.sga_id=? AND u.active=1 AND u.role IN "
                "('Leader SGA','Opérateur','Technicien') ORDER BY CASE u.role WHEN 'Leader SGA' THEN 0 WHEN 'Opérateur' THEN 1 ELSE 2 END, u.name", (sga_id,))
    ws = week_bounds()[0].isoformat()
    m30 = (today() - dt.timedelta(days=30)).isoformat()
    cls = q("""SELECT c.*, u.name user_name,
              (SELECT COUNT(*) FROM tasks k WHERE k.checklist_id=c.id AND k.due_date>=? AND k.due_date<=?) planned,
              (SELECT COUNT(*) FROM tasks k WHERE k.checklist_id=c.id AND k.due_date>=? AND k.due_date<=? AND k.status IN ('Réalisée','Confirmée')) done,
              (SELECT ROUND(AVG(k.duration_min)) FROM tasks k WHERE k.checklist_id=c.id AND k.duration_min IS NOT NULL AND k.due_date>=?) avg_dur,
              (SELECT ROUND(AVG(x.s)) FROM (SELECT SUM(ti.duration_min) s FROM tasks k JOIN task_items ti ON ti.task_id=k.id
                 WHERE k.checklist_id=c.id AND k.duration_min IS NOT NULL AND k.due_date>=? GROUP BY k.id) x) std_done,
              (SELECT SUM(i.duration_min) FROM checklist_items i WHERE i.checklist_id=c.id) std,
              (SELECT GROUP_CONCAT(DISTINCT i.frequency) FROM checklist_items i WHERE i.checklist_id=c.id) freqs,
              (SELECT COUNT(*) FROM checklist_items i WHERE i.checklist_id=c.id) n_items
              FROM checklists c LEFT JOIN users u ON u.id=c.assigned_to WHERE c.active=1 AND """ + in_clause("c.equipment_id", eq_ids)[0] + " ORDER BY c.code",
            [m30, today().isoformat(), m30, today().isoformat(), m30, m30] + ea)
    docs = q("SELECT * FROM documents WHERE " + ec + " ORDER BY title", ea)
    tags = q("SELECT * FROM tags WHERE sga_id=?", (sga_id,))
    def rate(tp):
        sel = [t for t in tags if t["type"] == tp]
        return pct(sum(1 for t in sel if t["status"] in ("Traité", "Contre-mesure")), len(sel)), len(sel)
    rcm_open = sum(1 for c in cls if c["activity_type"] == "RCM" and not c["transferred"])
    transferred = [c for c in cls if c["transferred"]]
    planned = sum(c["planned"] for c in cls)
    done = sum(c["done"] for c in cls)
    audits = {lv["key"]: q("SELECT a.*, u.name auditor FROM audits a LEFT JOIN users u ON u.id=a.auditor_id WHERE a.sga_id=? AND a.level=? "
                           "ORDER BY a.audit_date DESC, a.id DESC LIMIT 1", (sga_id, lv["key"]), one=True) for lv in AUDIT_LEVELS}
    soc = [t for t in tags if t["anomaly_type"] in SOC_HTR_TYPES]
    return {"s": s, "b": b, "eqs": eqs, "members": members, "cls": cls, "docs": docs,
            "sop": [d for d in docs if d["doc_type"] == "SOP"], "opl": [d for d in docs if d["doc_type"] == "OPL"],
            "tech": [d for d in docs if d["doc_type"] == "TECH"],
            "am_rate": rate("AM"), "rcm_rate": rate("RCM"), "safety_rate": rate("SAFETY"),
            "transferred": transferred, "transfer_rate": pct(len(transferred), len(transferred) + rcm_open),
            "planned": planned, "done": done, "real_rate": pct(done, planned), "audits": audits,
            "soc": [t for t in soc if t["anomaly_type"] == "Sources de contamination"],
            "htr": [t for t in soc if t["anomaly_type"] != "Sources de contamination"],
            "cm_count": sum(1 for t in tags if t["status"] == "Contre-mesure"), "tags_count": len(tags)}


@app.route("/sga-board")
def sga_board():
    lc, la = in_clause("s.line_id", allowed_line_ids())
    line_sgas = q("SELECT s.*, l.name line_name FROM sga s JOIN lines l ON l.id=s.line_id WHERE " + lc + " ORDER BY s.name", la)
    sgas = scoped_sgas() or line_sgas   # consultation : les SGA de ses lignes / usines (jamais celles d'une autre usine)
    sga_id = request.args.get("sga") or (str(sgas[0]["id"]) if sgas else None)
    if not sga_id:
        return render_template("message.html", title="Tableau SGA", message="Aucune SGA n'est encore créée.")
    data = sga_board_data(sga_id)
    editable = can("sga_board_edit") and (is_admin() or scope_sga_ids() is None or int(sga_id) in scope_sga_ids())
    return render_template("sga_board.html", d=data, sgas=sgas, sga_id=str(sga_id), editable=editable,
                           edit=request.args.get("edit") == "1" and editable)


@app.route("/sga-board/<int:sga_id>", methods=["POST"])
@require("sga_board_edit")
def sga_board_save(sga_id):
    ids = scope_sga_ids()
    if not (is_admin() or ids is None or sga_id in ids):
        abort(403)
    fields = ["charte", "objectifs", "centrage", "score_5s", "plan_5s", "kaizen", "mtbf", "mttr", "pertes_cadence", "pannes",
              "arrets_mineurs", "preparatifs"]
    vals = []
    for k in fields:
        v = request.form.get(k, "").strip()
        if k == "score_5s":
            v = int(v) if v.isdigit() else None
        vals.append(v)
    if q("SELECT 1 FROM sga_board WHERE sga_id=?", (sga_id,), one=True):
        ex("UPDATE sga_board SET " + ", ".join(k + "=?" for k in fields) + ", updated_at=?, updated_by=? WHERE sga_id=?",
           vals + [now(), g.user["id"], sga_id])
    else:
        ex("INSERT INTO sga_board(sga_id," + ",".join(fields) + ",updated_at,updated_by) VALUES(" + ",".join("?" * (len(fields) + 3)) + ")",
           [sga_id] + vals + [now(), g.user["id"]])
    if request.form.get("am_step") and is_admin():
        ex("UPDATE sga SET am_step=? WHERE id=?", (int(request.form["am_step"]), sga_id))
    flash("Tableau SGA mis à jour.", "success")
    return redirect(url_for("sga_board", sga=sga_id))


# ---------------------------------------------------------------------------
# Audits AM
# ---------------------------------------------------------------------------
def audit_auto_proofs(sga_id):
    d = sga_board_data(sga_id)
    b = d["b"]
    upd = "—"
    if b and b["updated_at"]:
        days = (today() - dt.datetime.strptime(b["updated_at"][:10], "%Y-%m-%d").date()).days
        upd = "MAJ il y a %d j" % days
    tag_total = d["tags_count"]
    treated = sum(1 for t in q("SELECT status FROM tags WHERE sga_id=?", (sga_id,)) if t["status"] in ("Traité", "Contre-mesure"))
    times = [c for c in d["cls"] if c["avg_dur"]]
    ci = "%d / %d min (réel / standard)" % (sum(c["avg_dur"] for c in times), sum((c["std_done"] or c["std"] or 0) for c in times)) if times else "—"
    return {"tags_count": "%d TAGs émis" % tag_total, "tag_rate": "%d %% traités" % pct(treated, tag_total),
            "soc_htr": "%d SOC · %d HTR" % (len(d["soc"]), len(d["htr"])), "sop_count": "%d SOP" % len(d["sop"]),
            "board_update": upd, "cm_count": "%d contre-mesures" % d["cm_count"], "ci_time": ci,
            "realization": "%d %% réalisées (30 j)" % d["real_rate"], "opl_count": "%d OPL" % len(d["opl"]),
            "transfer": "%d %% transférées" % d["transfer_rate"]}


def allowed_levels():
    return [lv for lv in AUDIT_LEVELS if can(lv["perm"])]


def audit_sgas_for(level):
    if level in ("Groupe OE", "Plant Manager") or is_admin():
        lc, la = in_clause("s.line_id", allowed_line_ids())
        return q("SELECT s.*, l.name line_name FROM sga s JOIN lines l ON l.id=s.line_id WHERE " + lc + " ORDER BY s.name", la)
    return scoped_sgas()


@app.route("/audits")
def audits():
    clause, args = data_scope("s.line_id", "a.sga_id")
    rows = q("""SELECT a.*, s.name sga_name, u.name auditor FROM audits a JOIN sga s ON s.id=a.sga_id LEFT JOIN users u ON u.id=a.auditor_id
               WHERE """ + clause + " ORDER BY a.audit_date DESC, a.id DESC", args)
    status = []
    sgas = scoped_sgas()
    for s in sgas:
        lv = {}
        for L in AUDIT_LEVELS:
            lv[L["key"]] = q("SELECT score, audit_date FROM audits WHERE sga_id=? AND level=? AND am_step=? ORDER BY audit_date DESC, id DESC LIMIT 1",
                             (s["id"], L["key"], s["am_step"]), one=True)
        ready = all(lv[L["key"]] and lv[L["key"]]["score"] >= AUDIT_THRESHOLD for L in AUDIT_LEVELS)
        status.append({"s": s, "lv": lv, "ready": ready})
    return render_template("audits.html", rows=rows, levels=AUDIT_LEVELS, allowed=allowed_levels(), status=status,
                           threshold=AUDIT_THRESHOLD)


@app.route("/audits/new", methods=["GET", "POST"])
def audit_new():
    allowed = allowed_levels()
    if not allowed:
        abort(403)
    level = request.values.get("level") or allowed[0]["key"]
    if level not in [lv["key"] for lv in allowed]:
        abort(403)
    sgas = audit_sgas_for(level)
    sga_id = request.values.get("sga") or (str(sgas[0]["id"]) if sgas else "")
    if not sga_id or int(sga_id) not in [s["id"] for s in sgas]:
        abort(403)
    s = q("SELECT * FROM sga WHERE id=?", (sga_id,), one=True)
    grid = AUDIT_GRID.get(s["am_step"], AUDIT_GRID_DEFAULT)
    proofs = audit_auto_proofs(sga_id)
    if request.method == "POST" and request.form.get("save") == "1":
        notes = []
        for i, (crit, key) in enumerate(grid):
            n = request.form.get("note_%d" % i, "")
            notes.append(int(n) if n.isdigit() else 0)
        score = round(sum(notes) / (5 * len(notes)) * 100)
        aid = ex("INSERT INTO audits(level,sga_id,am_step,auditor_id,audit_date,score,comment) VALUES(?,?,?,?,?,?,?)",
                 (level, sga_id, s["am_step"], g.user["id"], today().isoformat(), score, request.form.get("comment", "")))
        for i, (crit, key) in enumerate(grid):
            proof = request.form.get("proof_%d" % i, "").strip() or (proofs.get(key, "") if key else "")
            ex("INSERT INTO audit_items(audit_id,criterion,note,proof) VALUES(?,?,?,?)", (aid, crit, notes[i], proof))
        flash("Audit enregistré : score %d %%." % score, "success")
        return redirect(url_for("audit_detail", audit_id=aid))
    return render_template("audit_form.html", allowed=allowed, level=level, sgas=sgas, sga_id=str(sga_id), s=s, grid=grid,
                           proofs=proofs, threshold=AUDIT_THRESHOLD)


@app.route("/audits/<int:audit_id>")
def audit_detail(audit_id):
    a = q("SELECT a.*, s.name sga_name, s.line_id, u.name auditor FROM audits a JOIN sga s ON s.id=a.sga_id LEFT JOIN users u ON u.id=a.auditor_id WHERE a.id=?",
          (audit_id,), one=True) or abort(404)
    ensure_line(a["line_id"])
    items = q("SELECT * FROM audit_items WHERE audit_id=? ORDER BY id", (audit_id,))
    return render_template("audit_detail.html", a=a, items=items, threshold=AUDIT_THRESHOLD)


@app.route("/sga/<int:sga_id>/advance", methods=["POST"])
def sga_advance(sga_id):
    if not is_admin():
        abort(403)
    ex("UPDATE sga SET am_step=MIN(am_step+1, 7) WHERE id=?", (sga_id,))
    flash("La SGA passe à l'étape AM suivante.", "success")
    return redirect(url_for("audits"))


# ---------------------------------------------------------------------------
# PDR
# ---------------------------------------------------------------------------
@app.route("/pdr")
@require("pdr_view")
def pdr():
    parts = q("SELECT * FROM spare_parts ORDER BY reference")
    st = request.args.get("status", "")
    lc, la = in_clause("e.line_id", allowed_line_ids())
    uc, ua = users_scope("r.requester_id")
    rows = q("""SELECT r.*, p.reference part_ref, p.stock, p.min_stock, e.name eq_name, t.tag_code, u.name requester
               FROM pdr_requests r LEFT JOIN spare_parts p ON p.id=r.part_id LEFT JOIN equipment e ON e.id=r.equipment_id
               LEFT JOIN tags t ON t.id=r.tag_id LEFT JOIN users u ON u.id=r.requester_id
               WHERE ((r.equipment_id IS NOT NULL AND """ + lc + ") OR (r.equipment_id IS NULL AND " + uc + "))" +
             (" AND r.status=? " if st else " ") + "ORDER BY r.id DESC", la + ua + ([st] if st else []))
    kpi = {"low": sum(1 for p in parts if p["stock"] <= p["min_stock"]),
           "waiting": q("SELECT COUNT(*) n FROM pdr_requests WHERE status IN ('Demandée','Validée')", one=True)["n"],
           "ordered": q("SELECT COUNT(*) n FROM pdr_requests WHERE status='Commandée'", one=True)["n"],
           "received": q("SELECT COUNT(*) n FROM pdr_requests WHERE status='Réceptionnée' AND received_at>=?",
                         ((today() - dt.timedelta(days=7)).isoformat(),), one=True)["n"]}
    tc, ta = in_clause("t.line_id", allowed_line_ids())
    tags = q("SELECT t.id, t.tag_code, t.description FROM tags t WHERE t.status IN ('Nouveau','En cours') AND t.type='RCM' AND " + tc +
             " ORDER BY t.id DESC", ta)
    return render_template("pdr.html", parts=parts, rows=rows, kpi=kpi, tags=tags, st=st, statuses=PDR_STATUSES,
                           equipment=form_equipment())


@app.route("/pdr/request", methods=["POST"])
@require("pdr_request")
def pdr_request():
    f = request.form
    part = q("SELECT * FROM spare_parts WHERE id=?", (f.get("part_id") or 0,), one=True)
    des = part["designation"] if part else f.get("designation", "").strip()
    if not des or not f.get("qty"):
        flash("Article et quantité obligatoires.", "error")
        return redirect(url_for("pdr"))
    if f.get("equipment_id") and _int(f.get("equipment_id")) not in [e["id"] for e in form_equipment()]:
        abort(404)
    if f.get("tag_id"):
        load_tag(_int(f.get("tag_id")) or 0)
    n = q("SELECT COUNT(*)+41 n FROM pdr_requests", one=True)["n"]
    ex("""INSERT INTO pdr_requests(code,part_id,designation,qty,equipment_id,tag_id,requester_id,status,comment,created_at)
       VALUES(?,?,?,?,?,?,?, 'Demandée', ?, ?)""",
       ("DA-%04d" % n, part["id"] if part else None, des, float(f["qty"]), f.get("equipment_id") or None, f.get("tag_id") or None,
        g.user["id"], f.get("comment", ""), now()))
    flash("Demande PDR créée.", "success")
    return redirect(url_for("pdr"))


@app.route("/pdr/<int:rid>/<action>", methods=["POST"])
def pdr_action(rid, action):
    r = q("SELECT r.*, e.line_id eq_line_id FROM pdr_requests r LEFT JOIN equipment e ON e.id=r.equipment_id WHERE r.id=?",
          (rid,), one=True) or abort(404)
    if r["eq_line_id"] is not None:
        ensure_line(r["eq_line_id"])
    if action in ("validate", "refuse") and can("pdr_validate") and r["status"] == "Demandée":
        ex("UPDATE pdr_requests SET status=?, validated_by=?, validated_at=? WHERE id=?",
           ("Validée" if action == "validate" else "Refusée", g.user["id"], now(), rid))
    elif action == "order" and can("pdr_order") and r["status"] == "Validée":
        ex("UPDATE pdr_requests SET status='Commandée', ordered_at=?, expected_date=? WHERE id=?",
           (now(), request.form.get("expected_date") or (today() + dt.timedelta(days=7)).isoformat(), rid))
    elif action == "receive" and can("pdr_order") and r["status"] == "Commandée":
        ex("UPDATE pdr_requests SET status='Réceptionnée', received_at=? WHERE id=?", (now(), rid))
        if r["part_id"]:
            ex("UPDATE spare_parts SET stock=stock+? WHERE id=?", (r["qty"], r["part_id"]))
    else:
        abort(403)
    flash("Demande %s mise à jour." % r["code"], "success")
    return redirect(url_for("pdr"))


@app.route("/pdr/part", methods=["POST"])
def pdr_part():
    if not (can("pdr_order") or is_admin()):
        abort(403)
    f = request.form
    if f.get("id"):
        ex("UPDATE spare_parts SET stock=?, min_stock=? WHERE id=?", (float(f.get("stock") or 0), float(f.get("min_stock") or 0), f["id"]))
    elif f.get("reference") and f.get("designation"):
        try:
            ex("INSERT INTO spare_parts(reference,designation,stock,min_stock,unit,location) VALUES(?,?,?,?,?,?)",
               (f["reference"], f["designation"], float(f.get("stock") or 0), float(f.get("min_stock") or 0), f.get("unit") or "pcs", f.get("location", "")))
        except sqlite3.IntegrityError:
            flash("Cette référence existe déjà.", "error")
            return redirect(url_for("pdr"))
    flash("Article enregistré.", "success")
    return redirect(url_for("pdr"))


# ---------------------------------------------------------------------------
# Paramètres : usines, lignes, SGA, équipements
# ---------------------------------------------------------------------------
ENTITIES = {
    "plant": {"table": "plants", "label": "usine"},
    "line": {"table": "lines", "label": "ligne"},
    "sga": {"table": "sga", "label": "SGA"},
    "equipment": {"table": "equipment", "label": "équipement"},
    "organe": {"table": "organes", "label": "organe"},
}
TAB_OF = {"plant": "plants", "line": "lines", "sga": "sga", "equipment": "equipment", "organe": "organes"}


@app.route("/settings")
@require("settings")
def settings():
    tab = request.args.get("tab", "plants")
    pc, pa = in_clause("p.id", allowed_plant_ids())
    lc, la = in_clause("l.id", allowed_line_ids())
    plants = q("SELECT p.*, (SELECT COUNT(*) FROM lines l WHERE l.plant_id=p.id) n_lines FROM plants p WHERE " + pc + " ORDER BY name", pa)
    lines = q("SELECT l.*, p.name plant_name, (SELECT COUNT(*) FROM equipment e WHERE e.line_id=l.id) n_eq, "
              "(SELECT COUNT(*) FROM sga s WHERE s.line_id=l.id) n_sga FROM lines l JOIN plants p ON p.id=l.plant_id WHERE " + lc +
              " ORDER BY p.name, l.name", la)
    sgas = q("SELECT s.*, l.name line_name, p.name plant_name, (SELECT COUNT(*) FROM equipment e WHERE e.sga_id=s.id) n_eq, "
             "(SELECT COUNT(*) FROM user_sga us WHERE us.sga_id=s.id) n_users FROM sga s JOIN lines l ON l.id=s.line_id "
             "JOIN plants p ON p.id=l.plant_id WHERE " + lc + " ORDER BY p.name, l.name, s.name", la)
    eqs = q("SELECT e.*, l.name line_name, p.name plant_name, s.name sga_name, (SELECT COUNT(*) FROM organes o WHERE o.equipment_id=e.id) n_org "
            "FROM equipment e JOIN lines l ON l.id=e.line_id "
            "JOIN plants p ON p.id=l.plant_id LEFT JOIN sga s ON s.id=e.sga_id WHERE " + lc + " ORDER BY p.name, l.name, e.position", la)
    eq_filter = _int(request.args.get("eq"))
    oc, oa = in_clause("e.line_id", allowed_line_ids())
    organes = q("""SELECT o.*, e.reference eq_ref, e.name eq_name, l.name line_name FROM organes o JOIN equipment e ON e.id=o.equipment_id
                   JOIN lines l ON l.id=e.line_id WHERE """ + oc + """ AND (? IS NULL OR o.equipment_id=?)
                   ORDER BY l.name, e.position, e.reference, o.position, o.code""", oa + [eq_filter, eq_filter])
    n_organes = q("SELECT COUNT(*) n FROM organes o JOIN equipment e ON e.id=o.equipment_id WHERE " + oc, oa, one=True)["n"]
    return render_template("settings.html", tab=tab, plants=plants, lines=lines, sgas=sgas, eqs=eqs,
                           organes=organes, n_organes=n_organes, eq_filter=eq_filter)


def settings_target_allowed(entity, item):
    """Paramètres : un utilisateur non administrateur ne modifie que les éléments de ses usines / lignes."""
    if entity == "plant":
        return plant_allowed(item["id"])
    if entity == "line":
        return line_allowed(item["id"])
    if entity == "organe":
        e = q("SELECT line_id FROM equipment WHERE id=?", (item["equipment_id"],), one=True)
        return bool(e) and line_allowed(e["line_id"])
    return line_allowed(item["line_id"])


@app.route("/settings/<entity>", methods=["POST"])
@app.route("/settings/<entity>/<int:item_id>", methods=["POST"])
@require("settings")
def settings_save(entity, item_id=None):
    f = request.form
    if entity in ENTITIES and item_id:
        item = q("SELECT * FROM %s WHERE id=?" % ENTITIES[entity]["table"], (item_id,), one=True) or abort(404)
        if not settings_target_allowed(entity, item):
            abort(404)
    if entity == "plant" and not item_id and not is_global():
        abort(403)   # seule l'administration crée une usine
    if entity == "line" and not plant_allowed(f.get("plant_id")):
        abort(403)
    if entity in ("sga", "equipment") and not line_allowed(f.get("line_id")):
        abort(403)
    try:
        if entity == "plant":
            vals = (f["code"].strip(), f["name"].strip(), f.get("city", "").strip(), 1 if f.get("owner_edit") else 0)
            if item_id:
                ex("UPDATE plants SET code=?, name=?, city=?, owner_edit=? WHERE id=?", vals + (item_id,))
            else:
                ex("INSERT INTO plants(code,name,city,owner_edit) VALUES(?,?,?,?)", vals)
            tab = "plants"
        elif entity == "line":
            vals = (f["plant_id"], f.get("code", "").strip(), f["name"].strip())
            if item_id:
                ex("UPDATE lines SET plant_id=?, code=?, name=? WHERE id=?", vals + (item_id,))
            else:
                ex("INSERT INTO lines(plant_id,code,name) VALUES(?,?,?)", vals)
            tab = "lines"
        elif entity == "sga":
            vals = (f["line_id"], f["name"].strip(), f.get("description", "").strip(), int(f.get("am_step") or 1))
            if item_id:
                ex("UPDATE sga SET line_id=?, name=?, description=?, am_step=? WHERE id=?", vals + (item_id,))
                sid = item_id
            else:
                sid = ex("INSERT INTO sga(line_id,name,description,am_step,created_at) VALUES(?,?,?,?,?)", vals + (now(),))
            line_eq = {r["id"] for r in q("SELECT id FROM equipment WHERE line_id=?", (f["line_id"],))}
            eq_ids = [x for x in (_int(v) for v in f.getlist("equipment_ids")) if x in line_eq]
            ex("UPDATE equipment SET sga_id=NULL WHERE sga_id=?", (sid,))
            for e in eq_ids:
                ex("UPDATE equipment SET sga_id=? WHERE id=?", (sid, e))
                ex("UPDATE tags SET sga_id=? WHERE equipment_id=?", (sid, e))
            tab = "sga"
        elif entity == "equipment":
            line = q("SELECT * FROM lines WHERE id=?", (f["line_id"],), one=True)
            if not line:
                raise ValueError("Ligne obligatoire")
            sga_id = f.get("sga_id") or None
            if sga_id:
                s = q("SELECT * FROM sga WHERE id=?", (sga_id,), one=True)
                if not s or s["line_id"] != line["id"]:
                    raise ValueError("La SGA doit appartenir à la même ligne que l'équipement.")
            vals = (f["line_id"], sga_id, f.get("reference", "").strip(), f["name"].strip(), int(f.get("position") or 0))
            if item_id:
                ex("UPDATE equipment SET line_id=?, sga_id=?, reference=?, name=?, position=? WHERE id=?", vals + (item_id,))
                ex("UPDATE tags SET sga_id=?, line_id=? WHERE equipment_id=?", (sga_id, f["line_id"], item_id))
            else:
                ex("INSERT INTO equipment(line_id,sga_id,reference,name,position) VALUES(?,?,?,?,?)", vals)
            tab = "equipment"
        elif entity == "organe":
            eq = q("SELECT id, line_id FROM equipment WHERE id=?", (_int(f.get("equipment_id")),), one=True)
            if not eq or not line_allowed(eq["line_id"]):
                raise ValueError("Équipement obligatoire")
            name, code = f.get("name", "").strip(), f.get("code", "").strip() or None
            if not name:
                raise ValueError("Désignation obligatoire")
            if code and q("SELECT 1 FROM organes WHERE code=? AND id!=?", (code, item_id or 0), one=True):
                raise ValueError("Le code %s existe déjà" % code)
            position = _int(f.get("position") or 0)
            if position is None:
                raise ValueError("Ordre invalide")
            active = 0 if f.get("active") == "0" else 1
            if item_id:
                ex("UPDATE organes SET equipment_id=?, code=?, name=?, position=?, active=? WHERE id=?",
                   (eq["id"], code, name, position, active, item_id))
            else:
                ex("INSERT INTO organes(equipment_id, code, name, position, active) VALUES(?,?,?,?,1)", (eq["id"], code, name, position))
            tab = "organes"
        else:
            abort(404)
        flash("Enregistrement effectué.", "success")
    except (KeyError, ValueError, sqlite3.IntegrityError) as e:
        flash("Enregistrement impossible : %s" % e, "error")
        tab = TAB_OF.get(entity, "plants")
    if entity == "organe" and f.get("equipment_id"):
        return redirect(url_for("settings", tab=tab, eq=f.get("equipment_id")))
    return redirect(url_for("settings", tab=tab))


@app.route("/settings/<entity>/<int:item_id>/edit")
@require("settings")
def settings_edit(entity, item_id):
    if entity not in ENTITIES:
        abort(404)
    item = q("SELECT * FROM %s WHERE id=?" % ENTITIES[entity]["table"], (item_id,), one=True) or abort(404)
    if not settings_target_allowed(entity, item):
        abort(404)
    lc, la = in_clause("s.line_id", allowed_line_ids())
    ctx = dict(entity=entity, item=item, label=ENTITIES[entity]["label"], plants=scoped_plants(), lines=scoped_lines(),
               sgas=q("SELECT s.*, l.name line_name FROM sga s JOIN lines l ON l.id=s.line_id WHERE " + lc + " ORDER BY s.name", la))
    ctx["equipment"] = form_equipment()
    if entity == "sga":
        ctx["line_eq"] = q("SELECT e.*, s.name sga_name FROM equipment e LEFT JOIN sga s ON s.id=e.sga_id WHERE e.line_id=? ORDER BY e.position",
                           (item["line_id"],))
    return render_template("settings_edit.html", **ctx)


@app.route("/settings/<entity>/<int:item_id>/delete", methods=["POST"])
@require("settings")
def settings_delete(entity, item_id):
    if entity not in ENTITIES:
        abort(404)
    table = ENTITIES[entity]["table"]
    item = q("SELECT * FROM %s WHERE id=?" % table, (item_id,), one=True) or abort(404)
    if not settings_target_allowed(entity, item) or (entity == "plant" and not is_global()):
        abort(404)
    used = {
        "plant": "SELECT COUNT(*) n FROM lines WHERE plant_id=?",
        "line": "SELECT COUNT(*) n FROM equipment WHERE line_id=?",
        "sga": "SELECT COUNT(*) n FROM equipment WHERE sga_id=?",
        "equipment": "SELECT COUNT(*) n FROM tags WHERE equipment_id=?",
        "organe": """SELECT (SELECT COUNT(*) FROM tags t WHERE t.organe=x.label) + (SELECT COUNT(*) FROM checklist_items i WHERE i.organe=x.label)
                     + (SELECT COUNT(*) FROM countermeasures m WHERE m.organe=x.label) n
                     FROM (SELECT CASE WHEN code IS NULL OR code='' THEN name ELSE code || ' · ' || name END label FROM organes WHERE id=?) x""",
    }[entity]
    if entity == "organe" and q(used, (item_id,), one=True)["n"]:
        # organe déjà utilisé : il est désactivé (il disparaît des listes) au lieu d'être supprimé
        ex("UPDATE organes SET active=0 WHERE id=?", (item_id,))
        flash("Organe déjà utilisé : il est désactivé (il n'apparaît plus dans les listes) au lieu d'être supprimé.", "success")
    elif q(used, (item_id,), one=True)["n"]:
        flash("Suppression impossible : cet élément contient encore des données rattachées.", "error")
    else:
        if entity == "plant":
            ex("UPDATE users SET plant_id=NULL WHERE plant_id=?", (item_id,))
        ex("DELETE FROM %s WHERE id=?" % table, (item_id,))
        flash("Élément supprimé.", "success")
    return redirect(url_for("settings", tab=TAB_OF[entity]))


# ---------------------------------------------------------------------------
# Suppression complète (administrateur) : usine, ligne, SGA, équipement, organe
# ---------------------------------------------------------------------------
def _ids(sql, args=()):
    return [r[0] for r in db().execute(sql, args).fetchall()]


def _run_in(sql, ids):
    """Exécute « sql » avec « %s » remplacé par une liste d'identifiants (par paquets)."""
    ids = list(ids)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        db().execute(sql % ",".join("?" * len(part)), part)


def _has_table(name):
    return bool(db().execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def purge_tags(tag_ids):
    if not tag_ids:
        return
    photos = []
    for i in range(0, len(tag_ids), 500):
        part = tag_ids[i:i + 500]
        photos += [r[0] for r in db().execute("SELECT photo FROM tags WHERE photo IS NOT NULL AND photo!='' AND id IN (%s)"
                                              % ",".join("?" * len(part)), part).fetchall()]
    for sql in ("UPDATE task_items SET tag_id=NULL WHERE tag_id IN (%s)", "UPDATE pdr_requests SET tag_id=NULL WHERE tag_id IN (%s)",
                "UPDATE checklists SET origin_tag_id=NULL WHERE origin_tag_id IN (%s)",
                "UPDATE countermeasures SET tag_id=NULL WHERE tag_id IN (%s)", "DELETE FROM tag_history WHERE tag_id IN (%s)"):
        _run_in(sql, tag_ids)
    if _has_table("sap_log"):
        _run_in("UPDATE sap_log SET tag_id=NULL WHERE tag_id IN (%s)", tag_ids)
    _run_in("DELETE FROM tags WHERE id IN (%s)", tag_ids)
    for ph in photos:
        try:
            os.remove(os.path.join(UPLOADS, ph))
        except OSError:
            pass
        pg_store.delete_file(ph)


def purge_equipment(eq_ids):
    """Supprime les machines avec leurs TAGs, checklists, tâches, contre-mesures, documents et organes.
    Les demandes PDR (achats) sont conservées, sans machine."""
    if not eq_ids:
        return
    tag_ids, cl_ids = [], []
    for i in range(0, len(eq_ids), 500):
        part = eq_ids[i:i + 500]
        marks = ",".join("?" * len(part))
        tag_ids += _ids("SELECT id FROM tags WHERE equipment_id IN (%s)" % marks, part)
        cl_ids += _ids("SELECT id FROM checklists WHERE equipment_id IN (%s)" % marks, part)
    purge_tags(tag_ids)
    _run_in("DELETE FROM tbd_values WHERE equipment_id IN (%s)", list(eq_ids))
    doc_files = []
    for i in range(0, len(eq_ids), 500):
        part = eq_ids[i:i + 500]
        doc_files += [r["file"] for r in q("SELECT file FROM documents WHERE file IS NOT NULL AND equipment_id IN (%s)"
                                             % ",".join("?" * len(part)), part)]
    if doc_files:
        drop_photo_files(doc_files)
    if cl_ids:
        _run_in("DELETE FROM task_items WHERE task_id IN (SELECT id FROM tasks WHERE checklist_id IN (%s))", cl_ids)
        _run_in("DELETE FROM tasks WHERE checklist_id IN (%s)", cl_ids)
        _run_in("DELETE FROM checklist_items WHERE checklist_id IN (%s)", cl_ids)
        _run_in("UPDATE countermeasures SET checklist_id=NULL WHERE checklist_id IN (%s)", cl_ids)
        _run_in("DELETE FROM checklists WHERE id IN (%s)", cl_ids)
    for sql in ("DELETE FROM countermeasures WHERE equipment_id IN (%s)", "DELETE FROM documents WHERE equipment_id IN (%s)",
                "DELETE FROM organes WHERE equipment_id IN (%s)", "UPDATE pdr_requests SET equipment_id=NULL WHERE equipment_id IN (%s)",
                "DELETE FROM equipment WHERE id IN (%s)"):
        _run_in(sql, eq_ids)


def purge_sgas(sga_ids):
    """Supprime les SGA : leurs machines et TAGs sont conservés (sans SGA) ; tableau SGA, audits et rattachements supprimés."""
    if not sga_ids:
        return
    for sql in ("UPDATE equipment SET sga_id=NULL WHERE sga_id IN (%s)", "UPDATE tags SET sga_id=NULL WHERE sga_id IN (%s)",
                "DELETE FROM user_sga WHERE sga_id IN (%s)", "DELETE FROM sga_board WHERE sga_id IN (%s)",
                "DELETE FROM audit_items WHERE audit_id IN (SELECT id FROM audits WHERE sga_id IN (%s))",
                "DELETE FROM audits WHERE sga_id IN (%s)", "DELETE FROM tbd_values WHERE sga_id IN (%s)",
                "DELETE FROM sga WHERE id IN (%s)"):
        _run_in(sql, sga_ids)


def purge_lines(line_ids):
    if not line_ids:
        return
    eq_ids, sga_ids = [], []
    for lid in line_ids:
        eq_ids += _ids("SELECT id FROM equipment WHERE line_id=?", (lid,))
        sga_ids += _ids("SELECT id FROM sga WHERE line_id=?", (lid,))
    purge_equipment(eq_ids)
    purge_sgas(sga_ids)
    _run_in("DELETE FROM user_lines WHERE line_id IN (%s)", line_ids)
    _run_in("DELETE FROM lines WHERE id IN (%s)", line_ids)


def purge_plant(plant_id):
    purge_lines(_ids("SELECT id FROM lines WHERE plant_id=?", (plant_id,)))
    db().execute("DELETE FROM user_plants WHERE plant_id=?", (plant_id,))
    # usine principale des comptes concernés : une autre de leurs usines, sinon aucune
    db().execute("""UPDATE users SET plant_id=(SELECT MIN(up.plant_id) FROM user_plants up WHERE up.user_id=users.id)
                    WHERE plant_id=?""", (plant_id,))
    db().execute("DELETE FROM plants WHERE id=?", (plant_id,))


def delete_impact(entity, item):
    """Ce qui sera supprimé (affiché avant confirmation)."""
    if entity == "organe":
        label = organe_label(item)
        n = q("""SELECT (SELECT COUNT(*) FROM tags WHERE organe=?) + (SELECT COUNT(*) FROM checklist_items WHERE organe=?)
                 + (SELECT COUNT(*) FROM countermeasures WHERE organe=?) n""", (label, label, label), one=True)["n"]
        return {"deleted": [("organe", 1)], "kept": [("TAG / checklist / contre-mesure qui gardent ce libellé en texte", n)] if n else []}
    if entity == "sga":
        sid = item["id"]
        return {"deleted": [("SGA", 1), ("audit", q("SELECT COUNT(*) n FROM audits WHERE sga_id=?", (sid,), one=True)["n"]),
                            ("tableau SGA", q("SELECT COUNT(*) n FROM sga_board WHERE sga_id=?", (sid,), one=True)["n"]),
                            ("rattachement d'utilisateur", q("SELECT COUNT(*) n FROM user_sga WHERE sga_id=?", (sid,), one=True)["n"])],
                "kept": [("machine conservée (sans SGA)", q("SELECT COUNT(*) n FROM equipment WHERE sga_id=?", (sid,), one=True)["n"]),
                         ("TAG conservé (sans SGA)", q("SELECT COUNT(*) n FROM tags WHERE sga_id=?", (sid,), one=True)["n"])]}
    if entity == "equipment":
        eq_where, args = "e.id=?", (item["id"],)
    elif entity == "line":
        eq_where, args = "e.line_id=?", (item["id"],)
    else:
        eq_where, args = "e.line_id IN (SELECT id FROM lines WHERE plant_id=?)", (item["id"],)

    def n(sql):
        return q(sql % eq_where, args, one=True)["n"]
    out = []
    if entity == "plant":
        out.append(("ligne", q("SELECT COUNT(*) n FROM lines WHERE plant_id=?", (item["id"],), one=True)["n"]))
    if entity in ("plant", "line"):
        sga_where = "s.line_id=?" if entity == "line" else "s.line_id IN (SELECT id FROM lines WHERE plant_id=?)"
        out.append(("SGA", q("SELECT COUNT(*) n FROM sga s WHERE " + sga_where, args, one=True)["n"]))
        out.append(("audit", q("SELECT COUNT(*) n FROM audits a JOIN sga s ON s.id=a.sga_id WHERE " + sga_where, args, one=True)["n"]))
    out += [("machine", n("SELECT COUNT(*) n FROM equipment e WHERE %s")),
            ("organe", n("SELECT COUNT(*) n FROM organes o JOIN equipment e ON e.id=o.equipment_id WHERE %s")),
            ("TAG", n("SELECT COUNT(*) n FROM tags t JOIN equipment e ON e.id=t.equipment_id WHERE %s")),
            ("checklist", n("SELECT COUNT(*) n FROM checklists c JOIN equipment e ON e.id=c.equipment_id WHERE %s")),
            ("tâche", n("SELECT COUNT(*) n FROM tasks k JOIN checklists c ON c.id=k.checklist_id JOIN equipment e ON e.id=c.equipment_id WHERE %s")),
            ("contre-mesure", n("SELECT COUNT(*) n FROM countermeasures m JOIN equipment e ON e.id=m.equipment_id WHERE %s")),
            ("document", n("SELECT COUNT(*) n FROM documents d JOIN equipment e ON e.id=d.equipment_id WHERE %s"))]
    kept = []
    if entity == "plant":
        only = q("""SELECT COUNT(*) n FROM user_plants up WHERE up.plant_id=? AND NOT EXISTS
                    (SELECT 1 FROM user_plants o WHERE o.user_id=up.user_id AND o.plant_id!=?)""", (item["id"], item["id"]), one=True)["n"]
        kept.append(("utilisateur conservé mais sans aucune usine (il ne verra plus rien)", only))
    pdr = n("SELECT COUNT(*) n FROM pdr_requests r JOIN equipment e ON e.id=r.equipment_id WHERE %s")
    kept.append(("demande PDR conservée (sans machine)", pdr))
    return {"deleted": out, "kept": kept}


@app.route("/settings/<entity>/<int:item_id>/supprimer", methods=["GET", "POST"])
def settings_delete_confirm(entity, item_id):
    """Administrateur : suppression complète d'un élément du référentiel et de tout ce qui en dépend, après confirmation."""
    if not is_admin():
        abort(403)
    if entity not in ENTITIES:
        abort(404)
    item = q("SELECT * FROM %s WHERE id=?" % ENTITIES[entity]["table"], (item_id,), one=True) or abort(404)
    name = organe_label(item) if entity == "organe" else item["name"]
    impact = delete_impact(entity, item)
    if request.method == "POST":
        if request.form.get("confirm", "").strip().upper() != "SUPPRIMER":
            flash("Tapez SUPPRIMER pour confirmer la suppression.", "error")
        else:
            try:
                if entity == "organe":
                    if item["code"]:
                        db().execute("INSERT OR REPLACE INTO organes_deleted(code, deleted_at) VALUES(?,?)", (item["code"], now()))
                    db().execute("DELETE FROM organes WHERE id=?", (item_id,))
                elif entity == "equipment":
                    purge_equipment([item_id])
                elif entity == "sga":
                    purge_sgas([item_id])
                elif entity == "line":
                    purge_lines([item_id])
                else:
                    purge_plant(item_id)
                db().commit()
            except sqlite3.Error as e:
                db().rollback()
                flash("Suppression impossible : %s. Rien n'a été supprimé." % e, "error")
                return redirect(url_for("settings_delete_confirm", entity=entity, item_id=item_id))
            flash("%s « %s » supprimé%s." % (ENTITIES[entity]["label"].capitalize(), name, "e" if entity in ("plant", "line") else ""), "success")
            return redirect(url_for("settings", tab=TAB_OF[entity]))
    return render_template("settings_delete.html", entity=entity, item=item, name=name, label=ENTITIES[entity]["label"],
                           impact=impact, tab=TAB_OF[entity])


# ---------------------------------------------------------------------------
# Utilisateurs & accès
# ---------------------------------------------------------------------------
@app.route("/users", methods=["GET", "POST"])
@require("settings")
def users():
    if request.method == "POST":
        return save_user(None)
    uc, ua = users_scope("u.id")
    rows = q("""SELECT u.*, sv.name chef_name,
                (SELECT GROUP_CONCAT(p.name, ', ') FROM user_plants up JOIN plants p ON p.id=up.plant_id WHERE up.user_id=u.id) plant_name,
                (SELECT GROUP_CONCAT(l.name, ', ') FROM user_lines ul JOIN lines l ON l.id=ul.line_id WHERE ul.user_id=u.id) line_names
                FROM users u LEFT JOIN users sv ON sv.id=u.supervisor_id WHERE """ + uc + """ ORDER BY u.active DESC,
                CASE u.role WHEN 'Administrateur' THEN 0 ELSE 1 END, u.role, u.name""", ua)
    data = [{"u": r, "sgas": user_sga_names(r["id"]), "n_perms": len(json.loads(r["permissions"] or "[]"))} for r in rows]
    return render_template("users.html", data=data, role_defaults=ROLE_DEFAULTS, chefs=chef_list(), chef_of=CHEF_OF,
                           **user_form_refs())


def user_form_refs():
    """Usines, lignes et SGA proposées dans la fiche utilisateur (limitées au périmètre de la personne connectée)."""
    lc, la = in_clause("s.line_id", allowed_line_ids())
    return dict(plants=scoped_plants(), lines=scoped_lines(),
                sgas=q("SELECT s.*, l.name line_name, l.plant_id, p.name plant_name FROM sga s JOIN lines l ON l.id=s.line_id "
                       "JOIN plants p ON p.id=l.plant_id WHERE " + lc + " ORDER BY p.name, l.name, s.name", la))


def chef_list():
    uc, ua = users_scope("id")
    return q("SELECT id, name, role FROM users WHERE active=1 AND role IN (?,?) AND " + uc + " ORDER BY role DESC, name",
             list(CHEF_ROLES) + ua)


def save_user(user_id):
    f = request.form
    role = f.get("role")
    if role not in ROLES or not f.get("name") or not f.get("username"):
        flash("Nom, identifiant et type d'utilisateur obligatoires.", "error")
        return redirect(request.referrer or url_for("users"))
    if role == "Administrateur" and not is_admin():
        abort(403)   # seul un administrateur crée ou modifie un administrateur
    # Usines et lignes : limitées à celles de la personne qui enregistre ; les affectations qu'elle ne voit pas sont conservées
    mine = allowed_plant_ids()
    plant_ids = [x for x in (_int(v) for v in f.getlist("plant_ids")) if x is not None and (mine is None or x in mine)]
    known_plants = {p["id"] for p in q("SELECT id FROM plants")}
    plant_ids = [x for x in dict.fromkeys(plant_ids) if x in known_plants]
    hidden_plants, hidden_lines, hidden_sgas = [], [], []
    if user_id and mine is not None:
        hidden_plants = [r["plant_id"] for r in q("SELECT plant_id FROM user_plants WHERE user_id=?", (user_id,)) if r["plant_id"] not in mine]
        hidden_lines = [x for x in user_line_ids({"id": user_id}) if not line_allowed(x)]
        hidden_sgas = [r["sga_id"] for r in q("SELECT us.sga_id, s.line_id FROM user_sga us JOIN sga s ON s.id=us.sga_id WHERE us.user_id=?",
                                              (user_id,)) if not line_allowed(r["line_id"])]
    all_plants = plant_ids + hidden_plants
    if not all_plants and role not in ("Administrateur", "Groupe OE"):
        flash("Choisissez au moins une usine : un utilisateur ne voit que les données de ses usines.", "error")
        return redirect(request.referrer or url_for("users"))
    line_rows = {r["id"]: r["plant_id"] for r in q("SELECT id, plant_id FROM lines")}
    line_ids = [x for x in (_int(v) for v in f.getlist("line_ids")) if x in line_rows and line_rows[x] in plant_ids and line_allowed(x)]
    if role == "Administrateur":
        perms = PERM_KEYS
    elif f.get("perm_mode") == "custom":
        perms = [p for p in PERM_KEYS if f.get("perm_" + p)]
    else:
        perms = list(ROLE_DEFAULTS[role])
    if role != "Administrateur":
        # case « Modifier tous les TAGs de ses usines », indépendante du mode des droits
        perms = [p for p in perms if p != "tags_edit_plant"] + (["tags_edit_plant"] if f.get("edit_plant_tags") else [])
    try:
        if user_id:
            ex("UPDATE users SET name=?, username=?, email=?, role=?, plant_id=?, permissions=?, active=? WHERE id=?",
               (f["name"].strip(), f["username"].strip(), f.get("email", ""), role, all_plants[0] if all_plants else None, json.dumps(perms),
                1 if f.get("active", "1") == "1" else 0, user_id))
            if f.get("password"):
                ex("UPDATE users SET password_hash=?, must_change_password=? WHERE id=?",
                   (generate_password_hash(f["password"]), 0 if user_id == g.user["id"] else 1, user_id))
        else:
            if not f.get("password"):
                flash("Mot de passe obligatoire à la création.", "error")
                return redirect(url_for("users"))
            user_id = ex("INSERT INTO users(name,username,email,role,password_hash,plant_id,permissions,active,must_change_password) VALUES(?,?,?,?,?,?,?,1,1)",
                         (f["name"].strip(), f["username"].strip(), f.get("email", ""), role, generate_password_hash(f["password"]),
                          all_plants[0] if all_plants else None, json.dumps(perms)))
    except sqlite3.IntegrityError:
        flash("Cet identifiant existe déjà.", "error")
        return redirect(request.referrer or url_for("users"))
    ex("DELETE FROM user_plants WHERE user_id=?", (user_id,))
    for pid in all_plants:
        ex("INSERT OR IGNORE INTO user_plants(user_id, plant_id) VALUES(?,?)", (user_id, pid))
    ex("DELETE FROM user_lines WHERE user_id=?", (user_id,))
    for lid in line_ids + hidden_lines:
        ex("INSERT OR IGNORE INTO user_lines(user_id, line_id) VALUES(?,?)", (user_id, lid))
    ex("UPDATE users SET sap_user=? WHERE id=?", ((f.get("sap_user") or "").strip().upper() or None, user_id))
    sup = f.get("supervisor_id") if role in CHEF_OF else None
    if sup and _int(sup) not in [c["id"] for c in chef_list()]:
        sup = None
    ex("UPDATE users SET supervisor_id=? WHERE id=?", (sup or None, user_id))
    if role in CHEF_ROLES and f.get("team_form"):
        uc, ua = users_scope("id")
        visible = {r["id"] for r in q("SELECT id FROM users WHERE " + uc, ua)}
        members = [x for x in (_int(v) for v in f.getlist("team_ids")) if x in visible]
        ex("UPDATE users SET supervisor_id=NULL WHERE supervisor_id=?", (user_id,))
        for mid in members:
            ex("UPDATE users SET supervisor_id=? WHERE id=?", (user_id, mid))
    # SGA : seulement celles des usines / lignes de l'utilisateur
    restricted = {line_rows[x] for x in line_ids}
    ok_sga = []
    for r in q("SELECT s.id, s.line_id FROM sga s"):
        lp = line_rows.get(r["line_id"])
        if lp in plant_ids and line_allowed(r["line_id"]) and (lp not in restricted or r["line_id"] in line_ids):
            ok_sga.append(r["id"])
    ex("DELETE FROM user_sga WHERE user_id=?", (user_id,))
    for sid in [x for x in (_int(v) for v in f.getlist("sga_ids")) if x in ok_sga] + hidden_sgas:
        ex("INSERT OR IGNORE INTO user_sga(user_id,sga_id) VALUES(?,?)", (user_id, sid))
    flash("Utilisateur enregistré.", "success")
    return redirect(url_for("users"))


@app.route("/users/<int:user_id>", methods=["GET", "POST"])
@require("settings")
def user_edit(user_id):
    uc, ua = users_scope("id")
    u = q("SELECT * FROM users WHERE id=? AND " + uc, [user_id] + ua, one=True) or abort(404)
    if u["role"] == "Administrateur" and not is_admin():
        abort(403)
    if request.method == "POST":
        if u["username"] == ADMIN_USER and request.form.get("role") != "Administrateur":
            flash("Le compte administrateur principal doit rester administrateur.", "error")
            return redirect(url_for("user_edit", user_id=user_id))
        return save_user(user_id)
    perms = set(json.loads(u["permissions"] or "[]"))
    custom = sorted(perms - {"tags_edit_plant"}) != sorted(ROLE_DEFAULTS.get(u["role"], []))
    my_sgas = [r["sga_id"] for r in q("SELECT sga_id FROM user_sga WHERE user_id=?", (user_id,))]
    team_pool, team_ids = [], []
    if u["role"] in CHEF_ROLES:
        member_role = "Opérateur" if u["role"] == "Chef d'équipe Production" else "Technicien"
        mc, ma = users_scope("m.id")
        team_pool = q("""SELECT m.*, sv.name chef_name, (SELECT GROUP_CONCAT(s.name, ', ') FROM user_sga us JOIN sga s ON s.id=us.sga_id
                         WHERE us.user_id=m.id) sgas FROM users m LEFT JOIN users sv ON sv.id=m.supervisor_id
                         WHERE m.active=1 AND m.role=? AND """ + mc + " ORDER BY m.name", [member_role] + ma)
        team_ids = [m["id"] for m in team_pool if m["supervisor_id"] == u["id"]]
    my_plants = [r["plant_id"] for r in q("SELECT plant_id FROM user_plants WHERE user_id=?", (user_id,))]
    return render_template("user_edit.html", u=u, perms=perms, custom=custom, my_sgas=my_sgas, my_plants=my_plants,
                           my_lines=user_line_ids(u), role_defaults=ROLE_DEFAULTS, chefs=chef_list(), chef_of=CHEF_OF,
                           team_pool=team_pool, team_ids=team_ids, **user_form_refs())


# ---------------------------------------------------------------------------
# Divers
# ---------------------------------------------------------------------------
@app.route("/account", methods=["GET", "POST"])
def account():
    u = g.user
    if request.method == "POST":
        f = request.form
        if not check_password_hash(u["password_hash"], f.get("current", "")):
            flash("Mot de passe actuel incorrect.", "error")
        elif len(f.get("new", "")) < 8:
            flash("Le nouveau mot de passe doit contenir au moins 8 caractères.", "error")
        elif f.get("new") != f.get("confirm"):
            flash("Les deux nouveaux mots de passe ne sont pas identiques.", "error")
        elif f.get("new") == f.get("current"):
            flash("Le nouveau mot de passe doit être différent de l'actuel.", "error")
        else:
            ex("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?", (generate_password_hash(f["new"]), u["id"]))
            flash("Mot de passe modifié.", "success")
            return redirect(url_for("home"))
    return render_template("account.html")


# ---------------------------------------------------------------------------
# Photos des TAGs traités : téléchargement (.zip, une photo par N° de TAG) puis retrait de la base
# ---------------------------------------------------------------------------
ARCHIVE_STATUSES = ("Traité", "Contre-mesure")


def _photo_size(name):
    try:
        return os.path.getsize(os.path.join(UPLOADS, os.path.basename(name)))
    except OSError:
        return 0


def _photo_selection(f):
    """TAGs traités avec photo, selon les filtres (statuts, usine, résolus jusqu'au)."""
    statuses = [x for x in f.getlist("status") if x in ARCHIVE_STATUSES] or list(ARCHIVE_STATUSES)
    sc, sa = in_clause("t.status", statuses)
    sql = ("SELECT t.id, t.tag_code, t.photo, t.type, t.status, t.resolved_at, t.description, e.reference eq_ref, e.name eq_name, "
           "l.name line_name, p.name plant_name FROM tags t JOIN equipment e ON e.id=t.equipment_id JOIN lines l ON l.id=e.line_id "
           "JOIN plants p ON p.id=l.plant_id WHERE t.photo IS NOT NULL AND t.photo!='' AND " + sc)
    args = list(sa)
    if _int(f.get("plant")):
        sql += " AND p.id=?"; args.append(_int(f.get("plant")))
    if f.get("until"):
        sql += " AND substr(COALESCE(t.resolved_at, t.updated_at),1,10)<=?"; args.append(f.get("until")[:10])
    return q(sql + " ORDER BY t.tag_code", args), statuses


@app.route("/admin/photos", methods=["GET", "POST"])
def admin_photos():
    if not is_admin():
        abort(403)
    if request.method == "POST":   # préparer un lot
        rows, statuses = _photo_selection(request.form)
        if not rows:
            flash("Aucune photo de TAG traité ne correspond à ces critères.", "error")
            return redirect(url_for("admin_photos"))
        items = [{"id": r["id"], "code": r["tag_code"], "photo": r["photo"]} for r in rows]
        size = sum(_photo_size(r["photo"]) for r in rows)
        label = ", ".join(statuses)
        if _int(request.form.get("plant")):
            label += " · " + (q("SELECT name FROM plants WHERE id=?", (_int(request.form.get("plant")),), one=True) or {"name": ""})["name"]
        if request.form.get("until"):
            label += " · traités jusqu'au " + request.form.get("until")
        bid = ex("INSERT INTO photo_exports(created_at, created_by, label, items, n, size) VALUES(?,?,?,?,?,?)",
                 (now(), g.user["id"], label, json.dumps(items), len(items), size))
        return redirect(url_for("admin_photos", batch=bid))
    args = request.args
    rows, statuses = _photo_selection(args)
    all_photos = q("SELECT photo FROM tags WHERE photo IS NOT NULL AND photo!=''")
    referenced = {r["photo"] for r in all_photos}
    kept_docs = {r["file"] for r in q("SELECT file FROM documents WHERE file IS NOT NULL")}
    local = set(os.listdir(UPLOADS)) if os.path.isdir(UPLOADS) else set()
    usage, remote = None, set()
    if pg_store.enabled():
        try:
            usage = pg_store.diagnostics()
            remote = set(pg_store.list_files())
        except Exception as e:
            flash("Lecture de PostgreSQL impossible : %s" % e, "error")
    orphans = sorted((local | remote) - referenced - kept_docs)
    stats = dict(n_all=len(referenced), size_all=sum(_photo_size(p) for p in referenced),
                 n_sel=len(rows), size_sel=sum(_photo_size(r["photo"]) for r in rows),
                 n_orphans=len(orphans), size_orphans=sum(_photo_size(p) for p in orphans),
                 n_archived=q("SELECT COUNT(*) n FROM tags WHERE photo_archived IS NOT NULL", one=True)["n"])
    batch = q("SELECT * FROM photo_exports WHERE id=? AND deleted_at IS NULL", (_int(args.get("batch")) or 0,), one=True)
    batches = q("SELECT x.*, u.name author FROM photo_exports x LEFT JOIN users u ON u.id=x.created_by ORDER BY x.id DESC LIMIT 10")
    return render_template("admin_photos.html", stats=stats, usage=usage, plants=q("SELECT * FROM plants ORDER BY name"),
                           statuses=statuses, all_statuses=ARCHIVE_STATUSES, batch=batch, batches=batches, f=args,
                           shrink=_SHRINK, keep_days=pg_store.DAILY_KEEP, n_big=sum(1 for p in referenced if _photo_size(p) >= PHOTO_SHRINK_FROM))


@app.route("/admin/photos/<int:bid>.zip")
def admin_photos_zip(bid):
    """Le lot en .zip : une photo par TAG, nommée par son N° (TAG-0012.jpg), et un index.csv."""
    if not is_admin():
        abort(403)
    import csv, io, tempfile, zipfile
    from flask import send_file
    b = q("SELECT * FROM photo_exports WHERE id=?", (bid,), one=True) or abort(404)
    items = json.loads(b["items"] or "[]")
    info = {r["id"]: r for r in q("""SELECT t.id, t.tag_code, t.type, t.status, t.anomaly_type, t.description, t.organe,
                                     t.observed_at, t.resolved_at, e.reference eq_ref, e.name eq_name, l.name line_name, p.name plant_name
                                     FROM tags t JOIN equipment e ON e.id=t.equipment_id JOIN lines l ON l.id=e.line_id
                                     JOIN plants p ON p.id=l.plant_id""")}
    tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
    tmp.close()
    index = io.StringIO()
    w = csv.writer(index, delimiter=";")
    w.writerow(["N° TAG", "Fichier photo", "Usine", "Ligne", "Machine", "Organe", "Type", "Type d'anomalie", "Description",
                "Date d'observation", "Date de résolution", "Statut"])
    used = set()
    with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_STORED) as z:   # photos déjà compressées : pas de recompression
        for it in items:
            path = os.path.join(UPLOADS, os.path.basename(it["photo"]))
            data = None
            if os.path.exists(path):
                with open(path, "rb") as fh:
                    data = fh.read()
            elif pg_store.enabled():
                data = pg_store.read_file(it["photo"])
            name = secure_filename(it["code"]) + (os.path.splitext(it["photo"])[1].lower() or ".jpg")
            k = 2
            while name in used:   # deux photos pour un même N° (rare) : TAG-0012_2.jpg
                name = "%s_%d%s" % (secure_filename(it["code"]), k, os.path.splitext(it["photo"])[1].lower()); k += 1
            used.add(name)
            t = info.get(it["id"])
            if data is not None:
                z.writestr(name, data)
            w.writerow([it["code"], name if data is not None else "PHOTO INTROUVABLE"] +
                       ([t["plant_name"], t["line_name"], "%s · %s" % (t["eq_ref"], t["eq_name"]), t["organe"] or "", t["type"],
                         t["anomaly_type"], t["description"], (t["observed_at"] or "")[:10], (t["resolved_at"] or "")[:10], t["status"]]
                        if t else [""] * 10))
        z.writestr("index.csv", "\ufeff" + index.getvalue())
    ex("UPDATE photo_exports SET downloaded_at=? WHERE id=?", (now(), bid))
    resp = send_file(tmp.name, as_attachment=True, mimetype="application/zip",
                     download_name="photos_tags_traites_lot%d_%s.zip" % (bid, b["created_at"][:10]))
    resp.call_on_close(lambda: os.path.exists(tmp.name) and os.remove(tmp.name))
    return resp


@app.route("/admin/photos/<int:bid>/delete", methods=["POST"])
def admin_photos_delete(bid):
    """Retire de la base les photos d'un lot déjà téléchargé. Le TAG reste, avec la mention « photo archivée »."""
    if not is_admin():
        abort(403)
    b = q("SELECT * FROM photo_exports WHERE id=? AND deleted_at IS NULL", (bid,), one=True) or abort(404)
    if not b["downloaded_at"]:
        flash("Téléchargez d'abord le fichier .zip de ce lot.", "error")
        return redirect(url_for("admin_photos", batch=bid))
    if request.form.get("confirm", "").strip().upper() != "SUPPRIMER" or not request.form.get("checked"):
        flash("Cochez la case de vérification et tapez SUPPRIMER pour confirmer.", "error")
        return redirect(url_for("admin_photos", batch=bid))
    removed = []
    for it in json.loads(b["items"] or "[]"):
        # seulement si la photo du TAG n'a pas changé depuis la préparation du lot
        if db().execute("UPDATE tags SET photo='', photo_archived=? WHERE id=? AND photo=?", (now(), it["id"], it["photo"])).rowcount:
            removed.append(it["photo"])
    db().execute("UPDATE photo_exports SET deleted_at=? WHERE id=?", (now(), bid))
    db().commit()
    drop_photo_files(removed)
    errors = pg_store.compact() if pg_store.enabled() else None
    flash("%d photo(s) retirée(s) de la base (%.1f Mo libérés)." % (len(removed), (b["size"] or 0) / 1048576.0), "success")
    if errors:
        flash("La place sera réutilisée par les prochaines photos, mais n'a pas pu être rendue tout de suite : %s" % "; ".join(errors), "error")
    return redirect(url_for("admin_photos"))


_SHRINK = {"running": False, "done": 0, "total": 0, "saved": 0, "skipped": 0, "started": None, "finished": None, "error": None}


def _shrink_worker():
    """Réduit les photos existantes en arrière-plan, par paquets, sans jamais demander de place disque supplémentaire."""
    import threading
    st = _SHRINK
    try:
        conn = sqlite3.connect(DB, timeout=30)
        rows = conn.execute("SELECT id, photo FROM tags WHERE photo IS NOT NULL AND photo!=''").fetchall()
        st["total"] = len(rows)
        for i, (tid, photo) in enumerate(rows, 1):
            st["done"] = i
            path = os.path.join(UPLOADS, os.path.basename(photo))
            data = None
            if os.path.exists(path):
                if os.path.getsize(path) < PHOTO_SHRINK_FROM:
                    st["skipped"] += 1
                    continue
                with open(path, "rb") as fh:
                    data = fh.read()
            elif pg_store.enabled():
                data = pg_store.read_file(photo)
            small = shrink_image(data) if data and len(data) >= PHOTO_SHRINK_FROM and not photo.lower().endswith(".gif") else None
            if not small:
                st["skipped"] += 1
                continue
            new = os.path.splitext(photo)[0] + ".jpg"
            if new != photo and os.path.exists(os.path.join(UPLOADS, os.path.basename(new))):
                new = os.path.splitext(photo)[0] + "_r.jpg"   # ne jamais écraser la photo d'un autre TAG
            with open(os.path.join(UPLOADS, os.path.basename(new)), "wb") as fh:
                fh.write(small)
            pg_store.write_file(new, small)
            if new != photo:
                conn.execute("UPDATE tags SET photo=? WHERE id=? AND photo=?", (new, tid, photo))
                conn.commit()
                drop_photo_files([photo])
            st["saved"] += len(data) - len(small)
            if i % 20 == 0:
                pg_store.vacuum(("assetpilot_files",))   # la place libérée sert aux photos suivantes
        conn.close()
        pg_store.vacuum(("assetpilot_files",))
        errs = pg_store.compact(("assetpilot_files",))
        if errs:
            st["error"] = "Place réutilisable mais pas encore rendue au disque : " + "; ".join(errs)
        pg_store.save_db(DB)
    except Exception as e:
        st["error"] = str(e)
    finally:
        st["running"] = False
        st["finished"] = now()


@app.route("/admin/storage", methods=["POST"])
def admin_storage():
    """Libérer de la place dans PostgreSQL : copies de la base, compression des photos, compactage."""
    if not is_admin():
        abort(403)
    action = request.form.get("action")
    if action == "shrink":
        if not _SHRINK["running"]:
            import threading
            _SHRINK.update(running=True, done=0, total=0, saved=0, skipped=0, started=now(), finished=None, error=None)
            threading.Thread(target=_shrink_worker, daemon=True, name="makinti-photos").start()
        flash("Compression des photos lancée : la page se met à jour toute seule.", "success")
    elif action == "copies" and pg_store.enabled():
        keep = max(1, _int(request.form.get("keep")) or 3)
        n = pg_store.prune_copies(keep)
        errs = pg_store.compact(("assetpilot_store",))
        flash("%d ancienne(s) copie(s) de la base supprimée(s) ; les %d derniers jours sont gardés." % (n, keep), "success")
        if errs:
            flash("Place réutilisable mais pas encore rendue au disque : " + "; ".join(errs), "error")
    elif action == "compact" and pg_store.enabled():
        errs = pg_store.compact()
        flash("Compactage terminé." if not errs else "Compactage partiel : " + "; ".join(errs), "success" if not errs else "error")
    return redirect(url_for("admin_photos"))


@app.route("/admin/photos/direct-delete", methods=["POST"])
def admin_photos_direct_delete():
    """Urgence : retire tout de suite les photos des TAGs traités (photos déjà sauvegardées par l'administrateur)."""
    if not is_admin():
        abort(403)
    if request.form.get("confirm", "").strip().upper() != "SUPPRIMER":
        flash("Tapez SUPPRIMER pour confirmer.", "error")
        return redirect(url_for("admin_photos"))
    rows, _ = _photo_selection(request.form)
    names = [r["photo"] for r in rows]
    size = sum(_photo_size(n) for n in names)
    drop_photo_files(names)   # d'abord PostgreSQL : c'est là que la place manque
    for r in rows:
        db().execute("UPDATE tags SET photo='', photo_archived=? WHERE id=? AND photo=?", (now(), r["id"], r["photo"]))
    db().commit()
    if pg_store.enabled():
        try:
            pg_store.vacuum(("assetpilot_files",))
        except Exception as e:
            print("VACUUM :", e)
    flash("%d photo(s) de TAGs traités retirée(s) (%.1f Mo). Cliquez ensuite sur « Compacter maintenant »." % (len(names), size / 1048576.0),
          "success")
    return redirect(url_for("admin_photos"))


@app.route("/admin/photos/orphans", methods=["POST"])
def admin_photos_orphans():
    """Supprime les fichiers photo qui ne sont plus rattachés à aucun TAG (photos remplacées, TAGs supprimés…)."""
    if not is_admin():
        abort(403)
    referenced = {r["photo"] for r in q("SELECT photo FROM tags WHERE photo IS NOT NULL AND photo!=''")}
    referenced |= {r["file"] for r in q("SELECT file FROM documents WHERE file IS NOT NULL")}
    local = set(os.listdir(UPLOADS)) if os.path.isdir(UPLOADS) else set()
    remote = set(pg_store.list_files()) if pg_store.enabled() else set()
    orphans = sorted((local | remote) - referenced)
    drop_photo_files(orphans)
    errors = pg_store.compact() if pg_store.enabled() and orphans else None
    flash("%d photo(s) sans TAG supprimée(s)." % len(orphans), "success")
    if errors:
        flash("Place non rendue tout de suite : %s" % "; ".join(errors), "error")
    return redirect(url_for("admin_photos"))


@app.route("/admin/backup")
def admin_backup():
    """Téléchargement d'une copie cohérente de la base (administrateur uniquement)."""
    if not is_admin():
        abort(403)
    import tempfile
    from flask import send_file
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    dst = sqlite3.connect(tmp.name)
    db().backup(dst)
    dst.close()
    name = "makinti_sauvegarde_%s.db" % dt.datetime.now().strftime("%Y%m%d_%H%M")
    return send_file(tmp.name, as_attachment=True, download_name=name, mimetype="application/octet-stream")


# ---------------------------------------------------------------------------
# Concours de nom de l'application
# ---------------------------------------------------------------------------
CONTEST_PHASES = [("propositions", "Propositions"), ("vote", "Vote"), ("resultats", "Résultats"), ("ferme", "Fermé")]
CONTEST_MAX = 3


def contest_phase():
    r = q("SELECT value FROM meta WHERE key='contest_phase'", one=True)
    return r["value"] if r else "propositions"


def contest_state():
    phase = contest_phase()
    show_votes = phase == "resultats" or is_admin()
    rows = q("""SELECT n.*, u.name author, (SELECT COUNT(*) FROM contest_votes v WHERE v.name_id=n.id) votes
                FROM contest_names n LEFT JOIN users u ON u.id=n.user_id
                WHERE n.hidden=0 OR ?=1 ORDER BY n.id""", (1 if is_admin() else 0,))
    my_vote = q("SELECT name_id FROM contest_votes WHERE user_id=?", (g.user["id"],), one=True)
    items = []
    for r in rows:
        items.append(dict(id=r["id"], name=r["name"], reason=r["reason"] or "", mine=r["user_id"] == g.user["id"],
                          hidden=bool(r["hidden"]), votes=r["votes"] if show_votes else None,
                          author=r["author"] if (phase == "resultats" or is_admin()) else None))
    if show_votes:
        ranking = sorted([i for i in items if not i["hidden"]], key=lambda i: (-i["votes"], i["id"]))
    else:
        ranking = []
    return dict(phase=phase, phase_label=dict(CONTEST_PHASES)[phase], names=items, ranking=ranking[:5],
                mine=sum(1 for i in items if i["mine"]), max=CONTEST_MAX, my_vote=my_vote["name_id"] if my_vote else None,
                voters=q("SELECT COUNT(*) n FROM contest_votes", one=True)["n"],
                participants=q("SELECT COUNT(DISTINCT user_id) n FROM contest_names WHERE hidden=0", one=True)["n"],
                is_admin=is_admin())


@app.route("/concours")
def contest():
    return render_template("contest.html", st=contest_state(), phases=CONTEST_PHASES)


@app.route("/concours/data")
def contest_data():
    return jsonify(contest_state())


@app.route("/concours/ecran")
def contest_screen():
    return render_template("contest_screen.html", st=contest_state(),
                           link=request.host_url.rstrip("/") + url_for("contest"))


@app.route("/concours/proposer", methods=["POST"])
def contest_propose():
    if contest_phase() != "propositions":
        flash("Les propositions sont closes.", "error")
        return redirect(url_for("contest"))
    name = " ".join((request.form.get("name") or "").split())
    reason = " ".join((request.form.get("reason") or "").split())[:200]
    mine = q("SELECT COUNT(*) n FROM contest_names WHERE user_id=? AND hidden=0", (g.user["id"],), one=True)["n"]
    if not (2 <= len(name) <= 30):
        flash("Le nom doit faire entre 2 et 30 caractères.", "error")
    elif mine >= CONTEST_MAX:
        flash("Vous avez déjà fait vos %d propositions." % CONTEST_MAX, "error")
    elif q("SELECT 1 FROM contest_names WHERE lower(name)=lower(?) AND hidden=0", (name,), one=True):
        flash("« %s » a déjà été proposé : bonne idée, mais il faut en trouver un autre !" % name, "error")
    else:
        ex("INSERT INTO contest_names(name, reason, user_id, created_at) VALUES(?,?,?,?)", (name, reason, g.user["id"], now()))
        flash("Merci ! « %s » est ajouté au mur des propositions." % name, "success")
    return redirect(url_for("contest"))


@app.route("/concours/retirer/<int:nid>", methods=["POST"])
def contest_withdraw(nid):
    n = q("SELECT * FROM contest_names WHERE id=?", (nid,), one=True)
    if n and (n["user_id"] == g.user["id"] or is_admin()) and contest_phase() == "propositions":
        ex("DELETE FROM contest_votes WHERE name_id=?", (nid,))
        ex("DELETE FROM contest_names WHERE id=?", (nid,))
        flash("Proposition retirée.", "success")
    return redirect(url_for("contest"))


@app.route("/concours/voter/<int:nid>", methods=["POST"])
def contest_vote(nid):
    if contest_phase() != "vote":
        flash("Le vote n'est pas ouvert.", "error")
        return redirect(url_for("contest"))
    n = q("SELECT * FROM contest_names WHERE id=? AND hidden=0", (nid,), one=True)
    if not n:
        abort(404)
    ex("INSERT OR REPLACE INTO contest_votes(user_id, name_id, voted_at) VALUES(?,?,?)", (g.user["id"], nid, now()))
    flash("Votre vote pour « %s » est enregistré. Vous pouvez le changer jusqu'à la fin du vote." % n["name"], "success")
    return redirect(url_for("contest"))


@app.route("/concours/admin", methods=["POST"])
def contest_admin():
    if not is_admin():
        abort(403)
    phase = request.form.get("phase")
    if phase in dict(CONTEST_PHASES):
        ex("UPDATE meta SET value=? WHERE key='contest_phase'", (phase,))
        flash("Concours : phase « %s »." % dict(CONTEST_PHASES)[phase], "success")
    hide = request.form.get("toggle_hide")
    if hide:
        ex("UPDATE contest_names SET hidden=1-hidden WHERE id=?", (int(hide),))
        ex("DELETE FROM contest_votes WHERE name_id IN (SELECT id FROM contest_names WHERE id=? AND hidden=1)", (int(hide),))
    if request.form.get("reset_votes") == "1":
        ex("DELETE FROM contest_votes")
        flash("Votes remis à zéro.", "success")
    return redirect(url_for("contest"))



def storage_warning():
    """Avertit si la base n'est pas sur un disque persistant (Render sans disque = données effacées à chaque déploiement)."""
    if pg_store.enabled():
        err = pg_store.status()["last_error"]
        return ("Dernier enregistrement dans PostgreSQL en échec (%s). Nouvel essai automatique chaque minute." % err) if err else None
    if os.environ.get("RENDER") and not os.environ.get("DATA_DIR"):
        return ("La base de données n'est pas sur un disque persistant : Render l'efface à chaque déploiement ou redémarrage. "
                "Ajoutez un disque monté sur /var/data et la variable DATA_DIR=/var/data, puis restaurez votre sauvegarde.")
    if os.environ.get("RENDER") and not os.path.ismount(DATA_DIR):
        return ("Le dossier %s n'est pas un disque persistant : les données seront effacées au prochain déploiement. "
                "Vérifiez le disque du service sur Render (Disks → mount path %s)." % (DATA_DIR, DATA_DIR))
    return None


@app.route("/admin/restore", methods=["GET", "POST"])
def admin_restore():
    """Restauration d'une sauvegarde téléchargée par « Sauvegarder la base » (administrateur uniquement)."""
    if not is_admin():
        abort(403)
    if request.method == "POST":
        import tempfile, shutil
        day = request.form.get("day")
        f = request.files.get("backup")
        data = pg_store.read_copy(day) if day and pg_store.enabled() else None
        if not data and (not f or not f.filename):
            flash("Choisissez le fichier de sauvegarde (.db).", "error")
            return redirect(url_for("admin_restore"))
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        if data:
            with open(tmp.name, "wb") as fh:
                fh.write(data)
        else:
            f.save(tmp.name)
        try:
            src = sqlite3.connect(tmp.name)
            version = src.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
            n_users = src.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        except sqlite3.Error:
            os.unlink(tmp.name)
            flash("Ce fichier n'est pas une sauvegarde MAKINTI valide.", "error")
            return redirect(url_for("admin_restore"))
        if not version or version[0] not in MIGRATABLE_VERSIONS + (SCHEMA_VERSION,):
            src.close(); os.unlink(tmp.name)
            flash("Version de sauvegarde non prise en charge (%s)." % (version[0] if version else "inconnue"), "error")
            return redirect(url_for("admin_restore"))
        # copie de sécurité de la base actuelle, puis remplacement
        close_db(None)
        keep = DB + ".avant_restauration_%s" % dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        if os.path.exists(DB):
            shutil.copy2(DB, keep)
            pg_store.save_named(DB, "avant-restauration")
        dst = sqlite3.connect(DB)
        src.backup(dst)
        dst.close(); src.close(); os.unlink(tmp.name)
        init_db()  # mise à jour éventuelle vers la version actuelle, sans perte de données
        pg_store.save_db(DB)
        session.clear()
        flash("Sauvegarde restaurée (%d utilisateurs). Reconnectez-vous avec vos identifiants de la sauvegarde." % n_users, "success")
        return redirect(url_for("login"))
    copies = []
    if pg_store.enabled():
        try:
            copies = pg_store.daily_copies()
        except Exception as e:
            flash("Copies PostgreSQL illisibles : %s" % e, "error")
    return render_template("restore.html", warning=storage_warning(), copies=copies)


@app.route("/healthz")
def healthz():
    return "ok", 200


@app.route("/sw.js")
def service_worker():
    resp = send_from_directory(os.path.join(BASE, "static"), "sw.js", mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/uploads/<path:filename>")
def uploads(filename):
    return send_from_directory(UPLOADS, filename)


@app.route("/api/lines")
def api_lines():
    return jsonify([dict(id=r["id"], name=r["name"]) for r in q("SELECT * FROM lines WHERE plant_id=? ORDER BY name", (request.args.get("plant_id", 0),))
                    if line_allowed(r["id"])])


@app.route("/api/sgas")
def api_sgas():
    if not line_allowed(request.args.get("line_id", 0)):
        return jsonify([])
    return jsonify([dict(id=r["id"], name=r["name"]) for r in q("SELECT * FROM sga WHERE line_id=? ORDER BY name", (request.args.get("line_id", 0),))])


SAP = sap.register(app, dict(q=q, ex=ex, now=now, can=can, is_admin=is_admin, require=require, load_tag=load_tag,
                             chef_roles=CHEF_ROLES, team_ids=lambda u: [m["id"] for m in team_members(u)] if u["role"] in CHEF_ROLES else [],
                             scope_sga_ids=scope_sga_ids, in_clause=in_clause, line_ids=allowed_line_ids))
sap.render_template = render_template

@app.after_request
def persist_changes(resp):
    """Avec DATABASE_URL : chaque modification de la base est aussitôt enregistrée dans PostgreSQL."""
    conn = g.get("db")
    if conn is not None and pg_store.enabled() and conn.total_changes:
        conn.commit()
        pg_store.save_db(DB)
    return resp


os.makedirs(UPLOADS, exist_ok=True)
if pg_store.enabled():
    # Une erreur ici arrête le démarrage : on ne crée JAMAIS une base vide qui écraserait celle de PostgreSQL.
    if not pg_store.load_db(DB):
        print("PostgreSQL ne contient pas encore de base MAKINTI : elle sera créée puis enregistrée.")
init_db()
if pg_store.enabled():
    if not pg_store.save_db(DB):
        # PostgreSQL plein ou en lecture seule : on libère ce qui peut l'être (copies journalières), puis on réessaie.
        # Dans tous les cas la plateforme démarre : la base vient d'être rechargée depuis PostgreSQL (rien n'est écrasé),
        # un bandeau rouge prévient l'administrateur et l'enregistrement est retenté chaque minute.
        print("PostgreSQL : enregistrement impossible au démarrage ->", pg_store.emergency_free())
        if not pg_store.save_db(DB):
            # Toujours plein : on retire les photos des TAGs traités (sauvegardées par l'administratrice), comme demandé.
            _c = sqlite3.connect(DB)
            _rows = _c.execute("SELECT id, photo FROM tags WHERE photo IS NOT NULL AND photo!='' "
                               "AND status IN ('Traité','Contre-mesure')").fetchall()
            try:
                print("PostgreSQL : %d photo(s) de TAGs traités retirée(s)" % pg_store.delete_files([r[1] for r in _rows]))
                _c.executemany("UPDATE tags SET photo='', photo_archived=? WHERE id=?",
                               [(dt.datetime.now().strftime("%Y-%m-%d %H:%M"), r[0]) for r in _rows])
                _c.commit()
                pg_store.vacuum(("assetpilot_files",))
            except Exception as e:
                print("Retrait des photos impossible :", e)
            _c.close()
            for _r in _rows:
                try:
                    os.remove(os.path.join(UPLOADS, os.path.basename(_r[1])))
                except OSError:
                    pass
            pg_store.save_db(DB)
    pg_store.tune()
    try:
        print("Données MAKINTI ; %d photo(s) rechargée(s)." % pg_store.load_files(UPLOADS))
    except Exception as e:
        print("Photos non rechargées :", e)
    pg_store.start_watch(DB)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    print("MAKINTI — http://127.0.0.1:%d" % port)
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", host="127.0.0.1", port=port)
