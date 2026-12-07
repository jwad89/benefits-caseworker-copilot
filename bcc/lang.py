"""Language handling: detect English vs Spanish, and map Spanish query words to the
English terms the rules use.

This is a deliberately simple, inspectable baseline. The glossary was written on
2026-12-06 BEFORE the Spanish test questions existed, so it is not fitted to them.
A multilingual embedding model is the obvious upgrade; see docs/RESULTS.md.
"""
from __future__ import annotations

import re
import unicodedata

_ES_MARKERS = frozenset(
    "el la los las un una unos unas de del que en y o por para con sin mi mis su sus es son "
    "está están estoy tengo tiene tienen puedo puede pueden cuánto cuántos cuántas cuándo qué "
    "cómo dónde quién necesito necesita hay si no también pero porque ya muy más menos al lo le "
    "les nos se me te usted ustedes tú yo mí hijo hija hijos casa trabajo dinero cuenta "
    # Common verbs, so a short line such as "Ya no quiero vivir" (a crisis line) is read as Spanish.
    "quiero quiere quieres vivir morir ayuda ayudar ayúdame hablar solicitar aplicar alguien".split())

_ES_STOP = _ES_MARKERS | frozenset(
    "este esta estos estas ese esa eso cual cuales donde cuando como cuanto cuanta todo todos "
    "toda todas otro otra otros otras ser estar tener hacer dar ir ver saber decir poder deber "
    "debo debe deben tienes puedes sabe saben hace hacen va van voy fue era sea haya han ha he "
    "algo alguien nada siempre nunca entonces asi así aqui aquí alla allá ahora ahorita bueno "
    "oiga oye mire mira hola favor gracias señor señora".split())

# Spanish (accent-folded) -> English terms used by 7 CFR 273 and the Virginia manual.
GLOSSARY: dict[str, str] = {
    # people and households
    "hogar": "household", "hogares": "household", "familia": "household", "familiar": "household",
    "miembro": "member", "miembros": "member", "esposo": "spouse", "esposa": "spouse",
    "conyuge": "spouse", "pareja": "spouse", "hijo": "child", "hija": "child", "hijos": "children",
    "ninos": "children", "nino": "child", "menor": "child", "menores": "children",
    "padre": "parent", "madre": "parent", "padres": "parents", "abuelo": "elderly",
    "abuela": "elderly", "anciano": "elderly", "mayor": "elderly", "mayores": "elderly",
    "discapacidad": "disabled", "discapacitado": "disabled", "incapacidad": "disabled",
    "estudiante": "student", "estudiantes": "student", "universidad": "higher education",
    "colegio": "school", "escuela": "school", "inquilino": "boarder", "huesped": "boarder",
    "comen": "meals", "comida": "food", "comidas": "meals", "cocinan": "prepare meals",
    "compran": "purchase", "viven": "live", "vivo": "live", "vive": "live", "juntos": "together",
    "representante": "authorized representative", "autorizado": "authorized",
    "refugio": "shelter homeless", "albergue": "shelter homeless", "indigente": "homeless",
    "desamparado": "homeless", "calle": "homeless", "inmigrante": "alien", "ciudadano": "citizen",
    "ciudadania": "citizenship", "extranjero": "alien", "seguro social": "ssn",
    # application process
    "solicitud": "application", "solicitar": "apply application", "aplicar": "apply application",
    "aplicacion": "application", "formulario": "application form", "firma": "signature",
    "firmar": "sign", "nombre": "name", "direccion": "address", "entrevista": "interview",
    "telefono": "telephone", "telefonica": "telephone", "cita": "appointment interview",
    "perdi": "missed", "falte": "missed", "reprogramar": "reschedule", "dias": "days",
    "plazo": "time", "tiempo": "time", "rapido": "expedited", "urgente": "expedited",
    "emergencia": "expedited", "inmediato": "expedited", "inmediata": "expedited",
    "aprobar": "approve eligible", "aprobado": "approved eligible", "negar": "deny",
    "negado": "denied", "denegado": "denied", "rechazado": "denied", "retirar": "withdraw",
    "aviso": "notice", "carta": "notice", "decision": "determination",
    "verificacion": "verification", "verificar": "verify", "comprobante": "verification proof",
    "comprobantes": "verification proof", "prueba": "verification proof",
    "documento": "document", "documentos": "documents", "identidad": "identity",
    "identificacion": "identity", "residencia": "residency", "domicilio": "residency address",
    "colateral": "collateral contact", "contacto": "contact", "empleador": "employer",
    "patron": "employer", "jefe": "employer", "recertificacion": "recertification",
    "renovar": "recertification", "renovacion": "recertification", "periodo": "period",
    "certificacion": "certification", "reportar": "report", "informar": "report",
    "cambio": "change", "cambios": "changes", "aumento": "increase",
    # money
    "ingreso": "income", "ingresos": "income", "sueldo": "wages earned income",
    "salario": "wages earned income", "pago": "payment pay", "pagos": "payments",
    "cheque": "pay", "talon": "pay stub", "talones": "pay stubs", "colilla": "pay stub",
    "chamba": "job employment", "trabajo": "work employment", "empleo": "employment",
    "trabajar": "work", "horas": "hours", "propinas": "tips", "bruto": "gross",
    "bruta": "gross", "neto": "net", "neta": "net", "mensual": "monthly", "mes": "month",
    "semanal": "weekly", "quincenal": "biweekly", "cada": "every", "dos": "two",
    "semanas": "weeks", "propio": "self-employment", "negocio": "self-employment business",
    "independiente": "self-employment", "desempleo": "unemployment compensation",
    "pension": "pension", "jubilacion": "retirement", "manutencion": "child support",
    "pension alimenticia": "child support alimony", "regalo": "gift", "prestamo": "loan",
    "prestamos": "loans", "beca": "educational assistance grant", "becas": "educational assistance",
    "ahorros": "savings resources", "cuenta": "account", "banco": "bank", "carro": "vehicle",
    "coche": "vehicle", "auto": "vehicle", "vehiculo": "vehicle", "recursos": "resources",
    "bienes": "resources", "limite": "limit", "maximo": "maximum", "minimo": "minimum",
    "renta": "rent shelter", "alquiler": "rent shelter", "hipoteca": "mortgage shelter",
    "vivienda": "shelter housing", "utilidades": "utility", "luz": "utility electricity",
    "electricidad": "utility", "calefaccion": "heating utility", "agua": "water utility",
    "servicios": "utility", "deduccion": "deduction", "deducciones": "deductions",
    "descuento": "deduction", "medicos": "medical expenses", "medico": "medical",
    "medicinas": "medical", "medicamentos": "medical", "gastos": "expenses",
    "cuidado": "care", "guarderia": "dependent care", "nineria": "dependent care",
    "transporte": "transportation", "guagua": "bus transportation", "camion": "bus transportation",
    "estandar": "standard", "excluido": "excluded", "excluidos": "excluded",
    "cuentan": "counted", "contar": "count", "beneficio": "benefit", "beneficios": "benefits",
    "estampillas": "snap food stamps", "cupones": "snap", "tarjeta": "card ebt",
    "sobrepago": "overpayment", "militar": "military", "vacaciones": "vacation",
    "enfermedad": "sick", "huelga": "strike", "voluntario": "volunteer", "jurado": "jury",
    "fideicomiso": "trust", "intereses": "interest", "dividendos": "dividends",
    "estatal": "state", "agencia": "agency", "trabajador": "worker", "trabajadora": "worker",
    "caso": "case",
}


# Arabic spellings that vary between writers and speech-to-text: ta marbuta, alef maqsura,
# tatweel, and Arabic-Indic / Persian digits. Hamza on alef (أ إ آ) and short-vowel marks are
# combining characters after NFKD, so they are dropped with the Latin accents.
_AR_FOLD = str.maketrans({"ة": "ه", "ى": "ي", "ـ": None,
                          **{chr(0x0660 + i): str(i) for i in range(10)},
                          **{chr(0x06F0 + i): str(i) for i in range(10)}})


def fold(text: str) -> str:
    """Lowercase and strip accents (á -> a, ñ -> n); normalise Arabic spelling and digits."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower().translate(_AR_FOLD))
                   if not unicodedata.combining(c))


_ES_STOP_FOLDED = frozenset(fold(w) for w in _ES_STOP)


# Words that are just as common in English ("tell me", "no") are not evidence of Spanish.
_SHARED = frozenset({"me", "no", "a", "son", "come", "he", "solo", "sin", "pan", "red", "once", "fin"})
_EN_MARKERS = frozenset({"the", "i", "my", "is", "are", "do", "does", "can", "what", "how", "yes", "just",
                         "tell", "and", "to", "for", "of", "am", "have", "get", "you", "it", "this", "will",
                         "neither", "job", "if", "with", "need"})


_ARABIC_LETTER = re.compile("[ء-يٮ-ۓ]")   # Arabic letters, not digits or marks
_LATIN_LETTER = re.compile(r"[a-zA-ZáéíóúüñÁÉÍÓÚÜÑ]")

# Words of Egyptian colloquial Arabic (Masri) that formal Arabic does not use, in folded
# spelling. Written 2026-12-07 from general knowledge of the dialect, before the Arabic
# questions or scenarios were scored.
EGYPTIAN = frozenset(fold(w) for w in (
    "عايز عايزة عايزين ازاي إزاي دلوقتي دلوقت مش مفيش معيش معنديش مليش فين إيه ايه امتى إمتى ليه "
    "بتاع بتاعي بتاعة بتاعتي بتاعتنا بتاعك بتاعه كده كدا برضه برضو عشان علشان خالص لسه لسة امبارح بكرة "
    "النهارده ده دي دول اللي بقالي بقاله ازيك إزيك اوي أوي قوي بس يعني طب ماشي تمام حاجة حاجه "
    "حد ادتني ادتنا بيقولوا هاخد هندفع بيشتغل بشتغل مكفية مكفيه جوزي مراتي عيالي العيال ابني بنتي "
    "شغلانة فلوس اوضة أوضة تلات تلاتة اتنين تاني تانية التالت هيحصل اقدر أقدر اعمل أعمل وصلني "
    "ياريت يا ريت لو سمحت").split())


def egyptian_markers(text: str) -> int:
    """How many words of the text are Egyptian colloquial rather than formal Arabic."""
    return sum(w in EGYPTIAN for w in re.findall(r"\w+", fold(text)))


def detect_language(text: str) -> str:
    arabic = len(_ARABIC_LETTER.findall(text))
    if arabic and arabic >= len(_LATIN_LETTER.findall(text)):
        return "ar"
    if re.search(r"[¿¡ñ]", text.lower()):
        return "es"
    words = re.findall(r"[a-záéíóúüñ]+", text.lower())
    if not words:
        return "en"
    es = sum(w in _ES_MARKERS and w not in _SHARED for w in words)
    en = sum(w in _EN_MARKERS for w in words)
    return "es" if es >= 2 and es > en and es / len(words) >= 0.2 else "en"


def english_evidence(text: str) -> int:
    """How many plainly English function words the text uses (0 for 'la primera' or 'si')."""
    return sum(w in _EN_MARKERS for w in re.findall(r"[a-z]+", text.lower()))


def translate_query(text: str) -> str:
    """Map Spanish words to English terms; unknown words are kept (numbers, names)."""
    folded = fold(text)
    for phrase, english in GLOSSARY.items():
        if " " in phrase and phrase in folded:
            folded = folded.replace(phrase, " " + english + " ")
    out = []
    for word in re.findall(r"[a-z0-9$%]+", folded):
        if word in GLOSSARY:
            out.append(GLOSSARY[word])
        elif word not in _ES_STOP_FOLDED:
            out.append(word)
    return " ".join(out)


# --- Arabic -----------------------------------------------------------------
# Arabic (mostly Egyptian) words -> the English terms the rules use. Used only to choose which
# rule sentences to quote and to search by keyword; dense retrieval ranks the Arabic question as
# written. Written 2026-12-07 by the author of the Arabic test questions, so it is NOT
# independent of them; it was checked on tune items only (see docs/RESULTS.md).
AR_GLOSSARY_RAW: dict[str, str] = {
    # people and households
    "أسرة": "household", "أسر": "household", "عيلة": "household family", "بيت": "home household",
    "ساكن": "live", "ساكنة": "live", "عايش": "live", "عايشة": "live", "أوضة": "room boarder",
    "نزيل": "boarder", "أكل": "food", "وجبات": "meals", "وجبة": "meal", "بطبخ": "prepare meals",
    "يطبخ": "prepare meals", "بيطبخ": "prepare meals", "طبخ": "prepare meals", "بشتري": "purchase food",
    "يشتري": "purchase food", "بيشتري": "purchase food", "جوز": "spouse", "جوزي": "spouse",
    "زوج": "spouse", "الزوج": "spouse", "مرات": "spouse", "ابن": "child", "ابني": "child",
    "بنت": "child", "بنتي": "child", "طفل": "child", "طفلة": "child", "عيال": "children",
    "رضيع": "child", "أب": "parent", "أم": "parent", "مامتها": "parent", "والدتي": "parent elderly",
    "جدو": "elderly", "كبار": "elderly adults", "سنة": "age years", "إعاقة": "disabled disability",
    "عيان": "sick", "طالب": "student", "طالبة": "student", "طلبة": "student", "جامعة": "higher education",
    "كلية": "college higher education", "متفرغ": "full-time", "دوام": "time", "ممرضة": "attendant",
    "بتراعي": "care attendant", "متقدم": "applicant", "متقدمة": "applicant", "عميل": "client",
    "عميلة": "client", "رب": "head", "رعاية": "care foster", "بديلة": "foster", "صحابي": "friends",
    # application process
    "طلب": "application", "أقدم": "apply application", "تقديم": "application filing",
    "التقديم": "application filing", "قدمت": "filed application", "مقابلة": "interview",
    "تليفون": "telephone", "بالتليفون": "telephone", "ميعاد": "date appointment", "مهلة": "time period",
    "تجديد": "recertification", "أجدد": "recertification", "نجدد": "recertification",
    "شهادة": "certification", "إثبات": "verification", "إثباتات": "verification", "ورق": "documents",
    "ورقة": "document", "مستندات": "documents", "هوية": "identity", "كارنيه": "identity document",
    "مرور": "motor vehicle", "رفض": "denial deny", "أرفضها": "deny", "موافقة": "approval",
    "اتوافق": "approved", "مستعجلة": "expedited", "مستعجل": "expedited", "أسرع": "expedited",
    "يوم": "day", "أيام": "days", "أسحب": "withdraw", "تسحب": "withdraw", "إشعار": "notice",
    "جواب": "notice letter", "فاتتني": "missed", "فاتها": "missed", "فايت": "missed", "قرار": "decision",
    "متعاونة": "cooperate", "بوستة": "mail", "فاكس": "fax", "مكتب": "office agency", "مقاطعة": "county",
    "صندوق": "drop box", "فيرجينيا": "virginia", "أبلغ": "report", "تبلغ": "report", "بلغت": "reported",
    "الإبلاغ": "reporting", "تغيير": "change", "اتقللت": "reduced hours", "كارت": "ebt card",
    "المساعدة": "benefits", "مساعدة": "benefits", "سناب": "snap",
    # money
    "دخل": "income", "مرتب": "wages earned income", "مرتبه": "wages earned income",
    "مرتبها": "wages earned income", "كشف": "statement", "كشوف": "statements", "شغل": "work employment",
    "بشتغل": "work employment", "بيشتغل": "work employment", "إضراب": "strike", "نقابة": "union strike",
    "فلوس": "money income", "بنك": "bank resources", "حساب": "account", "توفير": "savings resources",
    "تحويش": "savings resources", "تحويشة": "savings resources", "رصيد": "balance resources",
    "عربية": "vehicle", "عربيتين": "vehicle", "ملكي": "home property", "ممتلكات": "property resources",
    "اتنازلت": "transferred", "قرض": "loan", "سلفة": "loan", "خيرية": "charity", "هدية": "gift",
    "دراسي": "educational", "مؤجل": "deferred", "معاش": "pension", "شيك": "payment check",
    "شيكات": "payments", "سوشيال": "social security", "سيكيوريتي": "social security",
    "بطالة": "unemployment compensation", "ضرايب": "tax", "ضريبي": "tax", "إعفاء": "credit",
    "محلفين": "jury", "تأمين": "insurance", "إجازة": "vacation", "إجازات": "vacation",
    "اترفدت": "terminated", "ساعات": "hours", "أسبوع": "weekly week", "شهر": "month",
    "شهري": "monthly", "متطوع": "volunteer", "مصروف": "stipend allowance", "معيشة": "living",
    "إيجار": "rent shelter", "سكن": "shelter housing", "موتيل": "shelter homeless", "مليش": "homeless",
    "كهربا": "utility electricity", "فاتورة": "utility bill", "تكاليف": "costs", "خصم": "deduction",
    "أخصم": "deduction", "القياسي": "standard", "طبي": "medical", "الطبية": "medical",
    "طبية": "medical", "أدوية": "medical", "دوا": "medical", "إيصالات": "receipts", "حضانة": "dependent care",
    "بالعيال": "dependent care", "الفقر": "poverty", "الإجمالي": "gross", "أقصى": "maximum",
    "حد": "limit", "قيمة": "value equity", "مبلغ": "amount", "دولار": "dollars",
}
AR_GLOSSARY = {fold(k): v for k, v in AR_GLOSSARY_RAW.items()}
_AR_PREFIXES = ("وال", "بال", "فال", "لل", "ال", "و", "ب", "ف", "ل")
_AR_SUFFIXES = ("هم", "ها", "نا", "ه", "ي", "ك")


def translate_query_ar(text: str) -> str:
    """Arabic words -> English rule terms, with the attached prefixes and pronoun endings
    removed when the whole word is not in the glossary. Unknown Arabic words are dropped;
    Latin words and numbers ('SSI', '401(k)', '20') are kept."""
    out = []
    for word in re.findall("[a-z0-9]+|[ء-ي]+", fold(text)):   # "الـSSI" -> "ال", "ssi"
        if word.isascii():
            out.append(word)
            continue
        options = [word] + [word[len(p):] for p in _AR_PREFIXES if word.startswith(p) and len(word) - len(p) >= 2]
        options += [o[: -len(s)] for o in list(options) for s in _AR_SUFFIXES if o.endswith(s) and len(o) - len(s) >= 2]
        hit = next((AR_GLOSSARY[o] for o in options if o in AR_GLOSSARY), None)
        if hit:
            out.append(hit)
    return " ".join(out)
