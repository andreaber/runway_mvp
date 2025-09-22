# =========================
# Imports y constantes
# =========================
import os, time, json, base64, requests
import streamlit as st
from dotenv import load_dotenv

API_BASE = "https://api.dev.runwayml.com/v1"
RUNWAY_VERSION = "2024-11-06"
VALID_RATIOS = ["1280:720","720:1280","1104:832","832:1104","960:960","1584:672"]


# =========================
# Helpers (API Runway)
# =========================
def load_key():
    """Carga RUNWAY_API_KEY desde .env y valida presencia."""
    load_dotenv()
    k = os.getenv("RUNWAY_API_KEY")
    if not k:
        raise RuntimeError("Falta RUNWAY_API_KEY en .env")
    return k

def req(method, url, headers, **kwargs):
    """Wrapper de requests con timeout y parseo JSON."""
    r = requests.request(method, url, headers=headers, timeout=120, **kwargs)
    r.raise_for_status()
    return r.json() if r.text.strip() else {}

def poll(task_id, headers, every=5, max_min=30):
    """Polling de tareas Runway hasta estado final o timeout."""
    url = f"{API_BASE}/tasks/{task_id}"
    end = time.time() + max_min * 60
    while True:
        j = req("GET", url, headers)
        s = (j.get("status") or "").upper()
        if s in ("SUCCEEDED", "FAILED", "CANCELLED") or time.time() > end:
            return j
        time.sleep(every)

def text_to_image(headers, prompt, ratio):
    """Paso 1 (opcional): Texto → Imagen."""
    return req("POST", f"{API_BASE}/text_to_image", headers,
               json={"model": "gen4_image", "promptText": prompt, "ratio": ratio})

def image_to_video(headers, image_uri, prompt, duration, ratio):
    """Paso 2: Imagen → Video."""
    return req("POST", f"{API_BASE}/image_to_video", headers, json={
        "model": "gen4_turbo",
        "promptImage": image_uri,
        "promptText": prompt,
        "ratio": ratio,
        "duration": duration
    })


# =========================
# Configuración UI (Streamlit)
# =========================
st.set_page_config(page_title="Runway MVP", page_icon="🎬", layout="centered")
st.title("Runway MVP · Text-to-Video / Image-to-Video")

# Guía breve (arriba)
st.markdown("""
### 🚀 Flujo de uso
1) Elegí **Modo**: *Texto → Video* o *Imagen → Video*  
2) Completá el **prompt** (y subí imagen si corresponde)  
3) Seleccioná **duración** y **aspect ratio**  
4) Click en **Generar** → **Preview** y **Descargar MP4**

> Sugerido: clips de **5–10 s** para respuesta rápida.  
> Nota: costos y tiempos dependen del modelo y la duración.
""")


# =========================
# Inputs principales
# =========================
prompt = st.text_input(
    "Prompt",
    value="",
    placeholder="Describe la escena (ej.: un gato cazando un alien al atardecer, estilo cinematográfico)"
)

col1, col2 = st.columns(2)
with col1:
    duration = st.selectbox("Duración", [5, 10], index=0)
with col2:
    ratio = st.selectbox("Aspect ratio", VALID_RATIOS, index=0)


# =========================
# Modo de entrada (Texto → Video | Imagen → Video)
# =========================
modo = st.radio("Modo", ["Texto → Video", "Imagen → Video"], horizontal=True)
img_file = st.file_uploader("Imagen base (PNG/JPG)", type=["png", "jpg", "jpeg"]) if modo == "Imagen → Video" else None


# =========================
# Acción: Generar
# =========================
if st.button("Generar"):
    # Validaciones iniciales
    if not prompt.strip():
        st.warning("Ingresá un prompt.")
        st.stop()
    if modo == "Imagen → Video" and not img_file:
        st.warning("Subí una imagen (PNG/JPG) o cambiá a Texto → Video.")
        st.stop()

    # Previsualización de imagen base (si aplica)
    if img_file:
        img_bytes = img_file.read()
        st.image(img_bytes, caption="Imagen base", use_container_width=True)
        st.session_state["_i2v_img_bytes"] = img_bytes
    else:
        st.session_state.pop("_i2v_img_bytes", None)

    try:
        # Cabeceras de autenticación
        key = load_key()
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "X-Runway-Version": RUNWAY_VERSION
        }

        # ---- Imagen base (según modo) ----
        with st.status("Preparando imagen base…", expanded=False) as s:
            if modo == "Texto → Video":
                # Genera imagen desde prompt
                t2i = text_to_image(headers, prompt, ratio)
                t_id = t2i.get("id"); s.update(label=f"Tarea imagen: {t_id}")
                info = poll(t_id, headers)
                if (info.get("status") or "").upper() != "SUCCEEDED":
                    st.error(f"Falló text_to_image: {json.dumps(info, ensure_ascii=False)}"); st.stop()
                img_uri = (info.get("output") or [None])[0]
                if not img_uri:
                    st.error("Sin URL de imagen."); st.stop()
            else:
                # Convierte bytes subidos a data URI (para image_to_video)
                mime = (img_file.type or "image/png")
                b64 = base64.b64encode(st.session_state["_i2v_img_bytes"]).decode("ascii")
                img_uri = f"data:{mime};base64,{b64}"
            s.update(state="complete")

        # ---- Generación de video ----
        with st.status("Generando video…", expanded=False) as s:
            i2v = image_to_video(headers, img_uri, prompt, duration, ratio)
            v_id = i2v.get("id") if isinstance(i2v, dict) else None
            if v_id: s.update(label=f"Tarea video: {v_id}")

            vinfo = poll(v_id, headers)

            # status (si viene como dict)
            status = (vinfo.get("status") or "").upper() if isinstance(vinfo, dict) else None
            if status and status != "SUCCEEDED":
                st.error(f"Falló image_to_video: {json.dumps(vinfo, ensure_ascii=False)}"); st.stop()

            # salida cruda (puede ser dict, list o str)
            raw_out = vinfo.get("output") if isinstance(vinfo, dict) else vinfo

            # normalizar URL
            url = None
            if isinstance(raw_out, dict):
                url = raw_out.get("video") or raw_out.get("output")
            elif isinstance(raw_out, list) and raw_out:
                first = raw_out[0]
                url = (first.get("video") or first.get("output")) if isinstance(first, dict) else first
            elif isinstance(raw_out, str):
                url = raw_out

            if not url:
                st.error("Sin URL de video (formato de salida no reconocido)."); st.stop()

            s.update(state="complete")


        # ---- Descarga y visualización ----
        with st.spinner("Descargando…"):
            r = requests.get(url, timeout=600)
            r.raise_for_status()
            data = r.content

        st.success("Listo ✅")
        st.video(data)
        st.download_button("Descargar MP4", data=data, file_name="runway_output.mp4", mime="video/mp4")

    except Exception as e:
        st.error(f"Error: {e}")


# =========================
# Notas técnicas
# =========================
st.markdown("""
---
### ℹ️ Notas técnicas
- Recomendado: prompts claros, videos cortos (5–10 s).  
- Si el servicio tarda en iniciar, es porque la instancia en Render/Streamlit se está despertando.  
- Los resultados dependen del modelo **gen4_turbo** de Runway.  
- Este MVP es demostrativo: en producción puede migrarse a **Flask/FastAPI + front React** sin reescribir la lógica.
""")
