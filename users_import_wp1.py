# -*- coding: utf-8 -*-
"""Équipe de la ligne WATER PET1 (CIEL), usine Cobomi : chefs d'équipe et opérateurs.
Le mot de passe provisoire n'est PAS dans le code : il est lu dans la variable d'environnement IMPORT_USERS_PASSWORD."""

# SGA de la ligne et machines rattachées (codes SAP)
WP1_SGA = {"SGA1": ["5001091", "5001093"], "SGA2": ["5001103", "5001106"], "SGA3": ["5001110"]}

# (nom, prénom, rôle, SGA, identifiant) — chaque chef d'équipe est suivi des opérateurs de son équipe
WP1_TEAM = [
    ("EL ASRI", "BOUCHAIB", "chef", None, "Belasri"),
    ("EL HANNAOUI", "KARIM", "op", "SGA1", "Kelhannaoui"),
    ("DOUBLALI", "ABDELWAHAB", "op", "SGA2", "Adoublali"),
    ("HERDA", "MOHAMED", "op", "SGA2", "Mherda"),
    ("GHAZADI", "MOHAMED", "op", "SGA3", "Mghazadi"),
    ("EL YAZIDI", "TAOUFIK", "op", "SGA1", "Telyazidi"),
    ("SAYAD", "BRAHIM", "chef", None, "Bsayad"),
    ("BADII", "ABDELBARI", "op", "SGA1", "Abadii"),
    ("EL HARRAM", "NASSIM", "op", "SGA2", "Nelharram"),
    ("BOUZAKRI", "AYMAN", "op", "SGA2", "Abouzakri"),
    ("BALADI", "HAMZA", "op", "SGA3", "Hbaladi"),
    ("HOURRI", "YOUSSEF", "op", "SGA1", "Yhourri"),
    ("SIBAK", "OMAR", "op", "SGA1", "Osibak"),
    ("HIZABRE", "LAHCEN", "chef", None, "Lhizabre"),
    ("DERDAKI", "AYOUB", "op", "SGA1", "Aderdaki"),
    ("KHATTABI", "ABDELOUAHD", "op", "SGA2", "Akhattabi"),
    ("MANYANI", "REDOUANE", "op", "SGA2", "Rmanyani"),
    ("DERDAKI", "HAMZA", "op", "SGA3", "Hderdaki"),
    ("RAZKI", "OSSAMA", "op", "SGA1", "Orazki"),
    ("ATIF", "NABIL", "op", "SGA1", "Natif"),
]
