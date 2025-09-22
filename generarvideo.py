# generarvideo.py
# PoC Runway API (api.dev.runwayml.com) – text->image (gen4_image) y image->video (gen4_turbo)
# Requisitos:
#   pip install requests python-dotenv
# .env (mismo directorio):
#   RUNWAY_API_KEY=tu_clave_aqui

import os, sys, time, json, argparse, base64, mimetypes
from pathlib import Path
import requests
from dotenv import load_dotenv

API_BASE = "https://api.dev.runwayml.com/v1"
RUNWAY_VERSION = "2024-11-06"  # header requerido

VALID_RATIOS = {"1280:720","720:1280","1104:832","832:1104","960:960","1584:672"}

def load_api_key():
    load_dotenv()
    key = os.getenv("RUNWAY_API_KEY")
    if not key:
        raise RuntimeError("No se encontró RUNWAY_API_KEY en .env")
    return key

def req(method, url, headers, **kwargs):
    r = requests.request(method, url, headers=headers, timeout=120, **kwargs)
    try:
        r.raise_for_status()
    except requests.HTTPError as e:
        try:
            detail = r.json()
        except Exception:
            detail = r.text
        raise RuntimeError(f"HTTP {r.status_code} {method} {url}: {detail}") from e
    return r.json() if r.text.strip() else {}

def poll_task(task_id, headers, interval_s=5, max_minutes=30):
    url = f"{API_BASE}/tasks/{task_id}"  # << CORRECTO
    deadline = time.time() + max_minutes * 60
    last = None
    while True:
        info = req("GET", url, headers)
        status = (info.get("status") or "").upper()
        if status != last:
            print(f"Estado: {status}")
            last = status
        if status in ("SUCCEEDED","FAILED","CANCELLED"):
            return info
        if time.time() > deadline:
            raise TimeoutError(f"Timeout esperando task {task_id} (último estado: {status})")
        time.sleep(interval_s)

def download(url, dest: Path):
    with requests.get(url, stream=True, timeout=600) as r:
        r.raise_for_status()
        total = int(r.headers.get("Content-Length", 0))
        done = 0
        with open(dest, "wb") as f:
            for chunk in r.iter_content(8192):
                if chunk:
                    f.write(chunk); done += len(chunk)
                    if total:
                        print(f"\rDescargando {dest.name}: {100*done/total:5.1f}%", end="", flush=True)
    print()

# --- 1) TEXT -> IMAGE ---
def create_text_to_image(headers, prompt_text, ratio):
    url = f"{API_BASE}/text_to_image"
    payload = {
        "model": "gen4_image",
        "promptText": prompt_text,
        "ratio": ratio
        # opcional: referenceImages: [{ "uri": "...", "tag": "..." }, ...]
    }
    return req("POST", url, headers, json=payload)

# --- 2) IMAGE -> VIDEO ---
def create_image_to_video(headers, image_uri, prompt_text, duration, ratio):
    url = f"{API_BASE}/image_to_video"
    payload = {
        "model": "gen4_turbo",
        "promptImage": image_uri,   # URL pública o data URI base64
        "promptText": prompt_text,  # opcional
        "ratio": ratio,
        "duration": duration
    }
    return req("POST", url, headers, json=payload)

def parse_args():
    ap = argparse.ArgumentParser(description="Runway PoC: text->image->video (polling /tasks/{id})")
    ap.add_argument("--prompt", required=True, help="Prompt base")
    ap.add_argument("--duration", type=int, default=5, help="Segundos de video (5 o 10)")
    ap.add_argument("--ratio", default="1280:720",
                    help='Aspect ratio: 1280:720,720:1280,1104:832,832:1104,960:960,1584:672')
    ap.add_argument("--out", default="salida.mp4", help="Archivo de salida del video")
    ap.add_argument("--skip_image", action="store_true", help="Usar --image_url o --image_path y saltar text_to_image")
    ap.add_argument("--image_url", type=str, help="URL de imagen existente (si --skip_image)")
    ap.add_argument("--image_path", type=str, help="Ruta a imagen local (se enviará como data URI si --skip_image)")
    return ap.parse_args()

def to_data_uri(path: str) -> str:
    mime = mimetypes.guess_type(path)[0] or "image/png"
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("utf-8")
    return f"data:{mime};base64,{b64}"

def main():
    args = parse_args()
    if args.ratio not in VALID_RATIOS:
        raise ValueError(f"ratio inválido: {args.ratio} (válidos: {sorted(VALID_RATIOS)})")

    api_key = load_api_key()
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "X-Runway-Version": RUNWAY_VERSION
    }

    # 1) Imagen base
    if args.skip_image:
        if not (args.image_url or args.image_path):
            raise ValueError("Usaste --skip_image pero no diste --image_url ni --image_path")
        image_uri = args.image_url or to_data_uri(args.image_path)
        print("Usando imagen existente.")
    else:
        print("Creando imagen con gen4_image…")
        t2i = create_text_to_image(headers, args.prompt, args.ratio)
        task_id = t2i.get("id")
        if not task_id:
            raise RuntimeError(f"Respuesta inesperada en text_to_image: {json.dumps(t2i, ensure_ascii=False)}")
        print("Task imagen:", task_id)
        info = poll_task(task_id, headers)
        if (info.get("status") or "").upper() != "SUCCEEDED":
            raise RuntimeError(f"text_to_image falló: {json.dumps(info, ensure_ascii=False)}")
        outputs = info.get("output") or []
        if not (isinstance(outputs, list) and outputs):
            raise RuntimeError(f"No se encontró URL de imagen en la salida: {json.dumps(info, ensure_ascii=False)}")
        image_uri = outputs[0]
        print("Imagen lista:", image_uri)

    # 2) Video desde la imagen
    print("Creando video con gen4_turbo (image_to_video)…")
    i2v = create_image_to_video(headers, image_uri, args.prompt, args.duration, args.ratio)
    vid_task_id = i2v.get("id")
    if not vid_task_id:
        raise RuntimeError(f"Respuesta inesperada en image_to_video: {json.dumps(i2v, ensure_ascii=False)}")
    print("Task video:", vid_task_id)

    vinfo = poll_task(vid_task_id, headers)
    if (vinfo.get("status") or "").upper() != "SUCCEEDED":
        raise RuntimeError(f"image_to_video falló: {json.dumps(vinfo, ensure_ascii=False)}")

    output_url = None
    for key in ("output_url", "output_url_signed"):
        if vinfo.get(key):
            output_url = vinfo[key]; break
    if not output_url:
        outs = vinfo.get("output")
        if isinstance(outs, list) and outs:
            output_url = outs[0]
    if not output_url:
        raise RuntimeError(f"No se encontró URL de salida de video: {json.dumps(vinfo, ensure_ascii=False)}")

    out_path = Path(args.out).resolve()
    print(f"Descargando a: {out_path}")
    download(output_url, out_path)
    print("✅ Listo:", out_path)

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("❌ Error:", e, file=sys.stderr)
        sys.exit(1)
