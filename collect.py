#!/usr/bin/env python3
"""Collecte gratuite : Google Actualités (RSS) -> articles.json.
Classement par mots-clés, sans IA ni clé API. Bibliothèque standard uniquement."""
import json, os, re, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "articles.json"
KEEP_DAYS, MAX_ITEMS, PER_FEED = 45, 120, 12

QUERIES = {
 "social": '(urssaf OR BOSS OR DSN OR "cotisations sociales" OR paie) when:7d',
 "compta": '("expert-comptable" OR "facturation électronique" OR "normes comptables" OR "plan comptable") when:7d',
 "fiscal": '("loi de finances" OR TVA OR "impôt sur les sociétés" OR DGFiP OR CFE) entreprises when:7d',
 "rh": '("droit du travail" OR "code du travail" OR "convention collective" OR "rupture conventionnelle") employeurs when:7d',
 "societes": '("droit des sociétés" OR "guichet unique" OR "bénéficiaires effectifs" OR greffe) when:7d',
}
# Ajoutez ici d'autres flux RSS vérifiés : ("social", "https://.../rss.xml")
EXTRA_FEEDS = []

KW = {
 "social": [r"urssaf", r"\bboss\b", r"\bdsn\b", r"cotisation", r"\bpaie\b", r"bulletin de paie", r"\bsmic\b", r"sécurité sociale", r"prévoyance", r"mutuelle", r"versement mobilité", r"prime de partage", r"titres?-restaurant"],
 "compta": [r"expert-comptable", r"comptab", r"\bbilan\b", r"facture électronique|facturation électronique|e-invoicing|e-reporting", r"plan comptable", r"normes comptables", r"commissaire aux comptes", r"liasse", r"plateforme agréée"],
 "fiscal": [r"\btva\b", r"impôt", r"fiscal", r"loi de finances|\bplf\b", r"dgfip", r"\bcfe\b", r"crédit d.impôt", r"bofip", r"redressement"],
 "rh": [r"droit du travail", r"code du travail", r"licenci", r"rupture conventionnelle", r"convention collective", r"\bcse\b", r"congé", r"contrat de travail", r"salarié", r"apprenti", r"assurance chômage", r"télétravail", r"prud.hom", r"inspection du travail"],
 "societes": [r"société", r"\bsas\b|\bsarl\b", r"greffe", r"guichet unique", r"bénéficiaires? effectifs?", r"statuts", r"assemblée générale", r"kbis", r"dissolution", r"cession de parts", r"dirigeant", r"bodacc", r"\brgpd\b|\bcnil\b"],
}
HIGH = [r"date limite", r"échéance", r"avant le \d", r"obligatoire|obligation", r"dès le", r"au 1er (janvier|février|mars|avril|juillet|septembre)", r"entre(nt)? en vigueur", r"sanction", r"redressement", r"nouveaux? (taux|barème|plafond|seuil)", r"plafond", r"\bsmic\b", r"loi de finances|\bplf\b|plfss|lfss", r"décret|arrêté", r"prend fin|fin du|dernier délai", r"revalorisation|augmente"]
RULE = [r"\btaux\b", r"plafond", r"\bsmic\b", r"barème", r"seuil", r"revalorisation", r"cotisation", r"échéance", r"franchise"]
NOISE = [r"horoscope", r"football", r"bitcoin|crypto", r"\bnba\b", r"ligue 1"]
DATE_RE = re.compile(r"\d{1,2}(?:er)?\s+(?:janvier|février|mars|avril|mai|juin|juillet|août|septembre|octobre|novembre|décembre)(?:\s+20\d\d)?", re.I)

WHO = {"social": "Employeurs et gestionnaires de paie", "compta": "Cabinets comptables et services comptabilité", "fiscal": "Dirigeants, services comptables et fiscalistes", "rh": "Employeurs, services RH et CSE", "societes": "Dirigeants, juristes et formalistes"}
ACT = {"social": "Contrôler le paramétrage de paie et la DSN concernés", "compta": "Vérifier les logiciels, procédures et clôtures concernés", "fiscal": "Contrôler les déclarations et acomptes concernés et leurs dates", "rh": "Mettre à jour contrats, règlements et pratiques RH concernés", "societes": "Contrôler statuts, registres et formalités concernés"}
GEMINI_MODEL = os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"  # modifiable via la variable GitHub GEMINI_MODEL
LABEL = {3: "impact fort", 2: "impact moyen", 1: "à surveiller"}

def has(pats, t): return sum(1 for p in pats if re.search(p, t))

def classify(title, feedcat):
    t = title.lower()
    if has(NOISE, t): return None
    scores = {c: has(p, t) for c, p in KW.items()}
    if sum(scores.values()) == 0: return None
    scores[feedcat] += 0.5
    cat = max(scores, key=scores.get)
    h = has(HIGH, t)
    imp = 3 if h >= 2 else 2 if h == 1 else 1
    rule = bool(has(RULE, t))
    dates = list(dict.fromkeys(DATE_RE.findall(title)))
    sum_ = f"Thème détecté : {cat}, {LABEL[imp]}." + (f" Date repérée : {', '.join(dates)}." if dates else "")
    synth = "\n".join([
        "Concernés : " + WHO[cat],
        "Impacts : " + ("possible changement d’un paramètre de paie ou de comptabilité (taux, plafond, barème, échéance)." if rule else "à évaluer après lecture de l’article."),
        "Actions : " + ACT[cat] + (f" ; date(s) repérée(s) : {', '.join(dates)}." if dates else "."),
        "À vérifier : lire l’article et confirmer sur la source officielle (BOSS, URSSAF, BOFiP, Légifrance). Fiche automatique établie à partir du titre."])
    return {"cat": cat, "imp": imp, "rule": rule, "sum": sum_, "synth": synth}

def gemini_enrich(arts):
    """Améliore thème, impact, résumé et synthèse avec Gemini (1 seule requête par jour).
    Sans clé ou en cas d'erreur, le classement par mots-clés est conservé."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key or not arts: return arts
    brief = [{"id": i, "cat": a["cat"], "title": a["title"], "src": a["src"], "date": a["date"]} for i, a in enumerate(arts)]
    prompt = ("Tu es analyste de veille pour un cabinet comptable et RH en France. Date du jour : " + date.today().isoformat() + ".\n"
      "Voici des titres d'actualités (JSON). Pour chacun, renvoie un objet avec : id (identique) ; "
      "keep (true seulement si cela concerne des employeurs, la paie, la comptabilité, la fiscalité ou le droit des sociétés en France) ; "
      "cat (social, compta, fiscal, rh ou societes) ; imp (3 = action ou échéance proche, 2 = impact moyen, 1 = à surveiller) ; "
      "sum (2 phrases maximum, fondées uniquement sur le titre, sans inventer de chiffre ni de date) ; "
      "synth (4 lignes séparées par \\n : « Concernés : … », « Impacts : … », « Actions : … », « À vérifier : … », prudent, à confirmer sur la source quand le titre ne suffit pas) ; "
      "rule (true si cela peut modifier un paramètre de paie ou de comptabilité : taux, plafond, Smic, barème, seuil, échéance). "
      "Réponds uniquement par un tableau JSON.\n" + json.dumps(brief, ensure_ascii=False))
    body = {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2, "maxOutputTokens": 8192}}
    try:
        req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models/" + GEMINI_MODEL + ":generateContent",
              data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "x-goog-api-key": key})
        r = json.load(urllib.request.urlopen(req, timeout=120))
        txt = re.sub(r"^```(?:json)?|```$", "", r["candidates"][0]["content"]["parts"][0]["text"].strip(), flags=re.M).strip()
        res = {o["id"]: o for o in json.loads(txt)}
    except Exception as e:
        print("Gemini ignoré, classement par mots-clés conservé :", e); return arts
    out = []
    for i, a in enumerate(arts):
        o = res.get(i)
        if o is None: out.append(a); continue
        if o.get("keep") is False: continue
        if o.get("cat") in KW: a["cat"] = o["cat"]
        if o.get("imp") in (1, 2, 3): a["imp"] = o["imp"]
        if isinstance(o.get("rule"), bool): a["rule"] = o["rule"]
        for k in ("sum", "synth"):
            if isinstance(o.get(k), str) and o[k].strip(): a[k] = o[k].strip()
        out.append(a)
    print(f"Gemini : {len(out)} articles retenus sur {len(arts)}")
    return out

def fetch(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (veille-bot)"})
        return urllib.request.urlopen(req, timeout=30).read()
    except Exception as e:
        print("Flux ignoré :", url[:80], e); return None

def parse(xml, feedcat, today):
    out = []
    try: root = ET.fromstring(xml)
    except ET.ParseError: return out
    for it in root.iter("item"):
        if len(out) >= PER_FEED: break
        g = lambda k: (it.findtext(k) or "").strip()
        raw, link = g("title"), g("link")
        title = re.sub(r" - [^-]+$", "", raw)
        src = g("source") or (raw.rsplit(" - ", 1)[-1] if " - " in raw else "")
        try: d = parsedate_to_datetime(g("pubDate")).date().isoformat()
        except Exception: d = today
        c = classify(title, feedcat) if title and link else None
        if c: out.append({**c, "date": d, "src": src, "url": link, "title": title})
    return out

def main():
    today = date.today().isoformat()
    feeds = [(c, "https://news.google.com/rss/search?q=" + urllib.parse.quote(q) + "&hl=fr&gl=FR&ceid=FR:fr") for c, q in QUERIES.items()] + EXTRA_FEEDS
    old = []
    if OUT.exists():
        try: old = json.loads(OUT.read_text(encoding="utf-8")).get("articles", [])
        except Exception: old = []
    seen = {a["title"].lower() for a in old}
    new = []
    for c, u in feeds:
        xml = fetch(u)
        for a in (parse(xml, c, today) if xml else []):
            if a["title"].lower() not in seen: seen.add(a["title"].lower()); new.append(a)
    new = gemini_enrich(new)
    limit = (date.today() - timedelta(days=KEEP_DAYS)).isoformat()
    arts = sorted([a for a in new + old if (a.get("date") or today) >= limit], key=lambda a: a.get("date") or today, reverse=True)[:MAX_ITEMS]
    OUT.write_text(json.dumps({"updated": today, "articles": arts}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(new)} nouveaux articles, {len(arts)} au total")

if __name__ == "__main__": main()
