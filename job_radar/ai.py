"""Short summaries and an assessment of each finalist with Gemini (free tier).

Only the public text of the job posting is sent, never personal data.
Without GEMINI_API_KEY, or if the quota runs out, the email simply goes without summaries.
"""
from __future__ import annotations

import json
import logging
import os
import time

import requests

from .models import Job
from .scoring import location_weight

log = logging.getLogger(__name__)
API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

PROMPT = """Eres un asistente que analiza ofertas de empleo para un candidato junior de cloud y DevOps.
Perfil del candidato (solo para valorar el encaje): {profile}

Para CADA oferta devuelve un objeto JSON con estas claves, usando SOLO lo que dice el texto (si algo no aparece, pon "No indicado"; no inventes nada):
- "id": el id de la oferta, tal cual
- "resumen": 2 frases en español: qué haría la persona y qué tipo de empresa es
- "modalidad": "Remoto", "Híbrido", "Presencial" o "No indicado"
- "ubicacion": ciudad y país
- "duracion": duración si son prácticas o contrato temporal, si no "No indicado"
- "remunerada": "Sí", "No" o "No indicado"
- "sueldo": sueldo o beca si el texto lo menciona, si no ""
- "requisitos": lista de hasta 4 requisitos clave, muy cortos
- "a_favor": lista de hasta 3 puntos positivos concretos (formación, mentoría, tecnologías, remoto…)
- "alertas": lista de hasta 3 señales de alerta concretas (prácticas sin pagar, pide experiencia senior, descripción vaga, intermediaria…). Lista vacía si no hay
- "anos_experiencia": entero, los años de experiencia profesional que la oferta EXIGE como requisito obligatorio (0 si no pide ninguno, si solo pide estudios o prácticas, o si la experiencia es solo deseable)
- "tipo_empresa": "startup" (empresa joven o pequeña que busca crecer, con financiación de inversores), "intermediaria" (agencia de selección, ETT o consultora que solo recluta para otro cliente), "pyme" (empresa pequeña establecida), "consolidada" (empresa grande o muy conocida) o "No indicado". Si reconoces la empresa por su nombre puedes usar lo que sepas de ella, si no la reconoces y el texto no lo dice, pon "No indicado"
- "exige_permiso_trabajo": true solo si la oferta exige ya tener permiso de trabajo, residencia, nacionalidad o autorización de un país (sin patrocinio de visado). Un ciudadano de la UE no lo necesita en España ni en la UE
- "exige_titulo": true solo si exige un máster o doctorado YA terminado como requisito obligatorio (false si es deseable)
- "exige_certificacion": true solo si exige una certificación como requisito obligatorio (false si es deseable)
- "ingles_exigido": nivel de inglés exigido (B1, B2, C1, C2, Nativo) o "No indicado"
- "valoracion": entero 1-5, calidad de la oferta para alguien junior
- "encaje": entero 1-5, encaje con el perfil del candidato

Devuelve SOLO un array JSON con un objeto por oferta.

OFERTAS:
{jobs}"""


def _payload(jobs: list[Job]) -> str:
    items = []
    for j in jobs:
        items.append(json.dumps({
            "id": j.key,
            "titulo": j.title,
            "empresa": j.company,
            "ubicacion": j.location,
            "texto": (j.description or "(sin descripción)")[:3500],
        }, ensure_ascii=False))
    return "\n".join(items)


def _call(model: str, key: str, prompt: str) -> requests.Response:
    return requests.post(
        API.format(model=model),
        headers={"x-goog-api-key": key, "content-type": "application/json"},
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
        },
        timeout=150,
    )


def _parse(resp: requests.Response) -> list[dict]:
    data = resp.json()
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    parsed = json.loads(text)
    return parsed if isinstance(parsed, list) else [parsed]


def check(cfg: dict) -> str:
    """Tiny call used by the check-setup mode. Returns the model that answered."""
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("falta el secret GEMINI_API_KEY")
    last = ""
    for model in cfg.get("models", []):
        r = _call(model, key, 'Responde solo con este JSON: [{"ok": true}]')
        if r.status_code == 200:
            _parse(r)
            return model
        last = f"{model}: HTTP {r.status_code}"
    raise RuntimeError(f"Gemini no responde ({last})")


def enrich(jobs: list[Job], cfg: dict, profile: str, errors: list[str]) -> None:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not cfg.get("enabled") or not key or not jobs:
        return
    models = list(cfg.get("models", []))
    batch = int(cfg.get("batch_size", 5))
    by_key = {j.key: j for j in jobs}

    failures = 0
    for i in range(0, len(jobs), batch):
        chunk = jobs[i:i + batch]
        prompt = PROMPT.format(profile=profile, jobs=_payload(chunk))
        done = False
        for model in list(models):  # next model if this one is overloaded or retired
            for attempt in range(3):
                try:
                    r = _call(model, key, prompt)
                except Exception as exc:
                    errors.append(f"gemini: {type(exc).__name__}")
                    r = None
                if r is not None and r.status_code == 404:  # retired name
                    models.remove(model)
                    break
                if r is not None and r.status_code == 200:
                    try:
                        items = _parse(r)
                    except (ValueError, KeyError, IndexError, TypeError):
                        continue  # malformed answer: ask again (the model may answer fine next time)
                    for item in items:
                        if isinstance(item, dict):
                            job = by_key.get(str(item.get("id", "")))
                            if job:
                                job.ai = item
                    done = True
                    break
                if r is not None and r.status_code not in (429, 500, 502, 503, 504):
                    errors.append(f"gemini · {model}: HTTP {r.status_code}")
                    break
                time.sleep((15, 40, 60)[attempt])  # overloaded or rate-limited: wait and retry
            if done:
                break
        if not done:
            failures += 1
            if not models:
                errors.append("gemini: ningún modelo disponible, revisa ai.models en config.yaml")
                return
            if failures >= 3:
                errors.append("gemini: demasiados fallos seguidos, el resto va sin resumen")
                return
        else:
            failures = 0
        time.sleep(float(cfg.get("pause_seconds", 5)))


def apply_to_score(jobs: list[Job], rules: dict | None = None) -> None:
    """Small, explained adjustment from the AI assessment."""
    for j in jobs:
        a = j.ai or {}
        try:
            fit = int(a.get("encaje", 3))
        except (TypeError, ValueError):
            fit = 3
        if fit != 3:
            j.score = round(j.score + (fit - 3) * 0.5, 1)
            j.reasons.append(f"encaje IA {fit}/5")
        try:
            years = int(a.get("anos_experiencia") or 0)
        except (TypeError, ValueError):
            years = 0
        if years >= 2 and not j.blocked:  # the regex missed it but the AI read the posting: same rule
            j.blocked = True
            j.score = round(j.score - 5, 1)
            j.reasons.append(f"pide {years}+ años de experiencia (según la IA)")
        kind = str(a.get("tipo_empresa", "")).strip().lower()
        if kind in ("startup", "intermediaria") and not j.blocked:  # not wanted: same rule as the regex filters
            j.blocked = True
            j.reasons.append({"startup": "parece una startup (según la IA)",
                              "intermediaria": "parece una intermediaria de selección (según la IA)"}[kind])
        elif kind == "pyme":
            j.score = round(j.score - 1, 1)
            j.reasons.append("empresa pequeña (según la IA)")
        region = location_weight(j.location, (rules or {}).get("location_weights"))[1]
        if a.get("exige_permiso_trabajo") is True and region not in ("España", "Europa remoto") and not j.blocked:
            j.blocked = True
            j.reasons.append("pide permiso de trabajo o nacionalidad que no tienes (según la IA)")
        if a.get("exige_titulo") is True and not j.blocked:
            j.blocked = True
            j.reasons.append("pide un máster o doctorado ya terminado (según la IA)")
        if a.get("exige_certificacion") is True:
            j.score = round(j.score - 1.5, 1)
            j.reasons.append("pide una certificación obligatoria (según la IA)")
        if str(a.get("ingles_exigido", "")).strip().lower() in ("c1", "c2", "nativo"):
            j.score = round(j.score - 2, 1)
            j.reasons.append("pide inglés por encima de B2 (según la IA)")
        if str(a.get("remunerada", "")).strip().lower() == "no":
            j.score = round(j.score - 1, 1)
            j.reasons.append("parece no remunerada")
