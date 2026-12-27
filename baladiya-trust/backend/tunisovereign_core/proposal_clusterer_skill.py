import re
import unicodedata

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from .base_skill import BaseAgentSkill


class DarjaProposalClustererSkill(BaseAgentSkill):
    skill_name = "DarjaProposalClustererSkill"
    ALIASES = {
        "installation": "install",
        "installer": "install",
        "ajouter": "install",
        "nzidou": "install",
        "نزيدو": "install",

        "eclairage": "lighting",
        "lampadaire": "lighting",
        "lampadaires": "lighting",
        "led": "lighting",
        "poteau": "lighting",
        "poteaux": "lighting",
        "dhaw": "lighting",
        "dhlama": "lighting",
        "ضو": "lighting",
        "الضو": "lighting",
        "انارة": "lighting",
        "ظلام": "lighting",

        "quartier": "neighborhood",
        "houma": "neighborhood",
        "houmetna": "neighborhood",
        "hay": "neighborhood",
        "cite": "neighborhood",
        "douar": "neighborhood",
        "حومة": "neighborhood",
        "الحومة": "neighborhood",
        "حومتنا": "neighborhood",

        "reparation": "repair",
        "reparer": "repair",
        "maintenance": "repair",
        "entretien": "repair",
        "nsal7ou": "repair",
        "نصلحو": "repair",
        "khayeb": "damaged",
        "m7afra": "damaged",
        "mkasra": "damaged",
        "خايب": "damaged",
        "مكسرة": "damaged",
        "محفرة": "damaged",

        "route": "road",
        "routes": "road",
        "rue": "road",
        "trottoir": "road",
        "tri9": "road",
        "trik": "road",
        "kayess": "road",
        "kayas": "road",
        "طريق": "road",
        "الطريق": "road",
        "كياس": "road",
        "الكياس": "road",

        "dechets": "waste",
        "ordures": "waste",
        "poubelle": "waste",
        "poubelles": "waste",
        "zibla": "waste",
        "zebla": "waste",
        "zbel": "waste",
        "camyoun": "waste",
        "camion": "waste",
        "زبل": "waste",
        "زبلة": "waste",
        "نظافة": "waste",

        "egout": "drainage",
        "egouts": "drainage",
        "assainissement": "drainage",
        "wad": "drainage",
        "تطهير": "drainage",
        "بالوعة": "drainage",

        "eau": "water",
        "fuite": "water",
        "maa": "water",
        "الماء": "water",
        "ما": "water",

        "ecole": "school",
        "lycee": "school",
        "college": "school",
        "madrsa": "school",
        "madrassa": "school",
        "مدرسة": "school",
        "المدرسة": "school",

        "dispensaire": "clinic",
        "hopital": "clinic",
        "sbitar": "clinic",
        "مستوصف": "clinic",

        "stade": "sports",
        "terrain": "sports",
        "mal3ab": "sports",
        "ملعب": "sports",
        "jardin": "park",
        "parc": "park",
    }

    STOP_WORDS = {
        "de", "du", "des", "d", "le", "la", "les",
        "un", "une", "dans", "notre", "pour", "et",
        "en", "au", "aux", "public", "publique",
        "nhebou", "fi", "fil", "il", "el", "l",
        "mta3", "ta3", "barcha", "brcha", "w",
        "نحبو", "في", "برشا", "و",
    }

    @classmethod
    def normalize(cls, text):
        text = unicodedata.normalize("NFKD", text.casefold())

        text = "".join(
            character
            for character in text
            if not unicodedata.combining(character)
        )

        text = text.replace("ـ", "")

        tokens = re.findall(
            r"[^\W_]+",
            text,
            flags=re.UNICODE,
        )

        return " ".join(
            cls.ALIASES.get(token, token)
            for token in tokens
            if token not in cls.STOP_WORDS
        )

    def execute(self, source, candidates, threshold=0.60):
        if not 0 < threshold <= 1:
            raise ValueError(
                "Le seuil doit être supérieur à 0 "
                "et inférieur ou égal à 1."
            )

        result = {
            "proposal_id": source["id"],
            "method": "TFIDF_DARJA_LEXICON",
            "threshold": threshold,
            "requires_human_review": True,
            "matches": [],
        }

        source_text = self.normalize(source["title"])

        if not source_text:
            return result

        selected = []
        texts = [source_text]
        seen = {source["id"]}

        for candidate in candidates:
            if candidate["municipality_id"] != source["municipality_id"]:
                continue

            if candidate["id"] in seen:
                continue

            text = self.normalize(candidate["title"])

            if not text:
                continue

            seen.add(candidate["id"])
            selected.append(candidate)
            texts.append(text)

        if not selected:
            return result

        vectorizer = TfidfVectorizer(
            analyzer="char_wb",
            ngram_range=(3, 5),
        )

        vectors = vectorizer.fit_transform(texts)

        scores = cosine_similarity(
            vectors[0:1],
            vectors[1:],
        ).ravel()

        for candidate, score in zip(selected, scores):
            if score >= threshold:
                result["matches"].append({
                    "proposal_id": candidate["id"],
                    "title": candidate["title"],
                    "location_description": candidate.get(
                        "location_description", ""
                    ),
                    "similarity_score": round(float(score), 3),
                })

        result["matches"].sort(
            key=lambda item: (
                -item["similarity_score"],
                item["proposal_id"],
            )
        )

        return result