import os
import io
import base64
import time
import requests
import sqlite3
from datetime import datetime
from typing import List, Optional
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from threading import Thread
from groq import Groq
from twilio.rest import Client
from twilio.twiml.voice_response import VoiceResponse, Record
from openai import OpenAI

# ------------------ CONFIG ------------------
load_dotenv()

LLM_API_KEY = os.getenv("LLM_API_KEY")
if not LLM_API_KEY:
    print("⚠ WARNING: LLM_API_KEY not set.")

# Initialize Groq Client
client = Groq(api_key=LLM_API_KEY)

# Twilio & Sarvam & OpenAI Config
TWILIO_SID = os.getenv("TWILIO_SID")
TWILIO_AUTH = os.getenv("TWILIO_AUTH")
TWILIO_NUMBER = os.getenv("TWILIO_NUMBER")
SARVAM_API_KEY = os.getenv("SARVAM_API_KEY")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
BASE_URL = os.getenv("BASE_URL")  # Required for Twilio webhooks

# Clients
twilio_client = Client(TWILIO_SID, TWILIO_AUTH) if TWILIO_SID and TWILIO_AUTH else None
openai_client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

# ------------------ FASTAPI SETUP ------------------
from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup: Print Config Status
    print("------------------------------------------------")
    print(f"🔧 CONFIG CHECK:")
    print(f"   BASE_URL: {BASE_URL}")
    print(f"   TWILIO_SID: {'✅ SET' if TWILIO_SID else '❌ MISSING'}")
    print(f"   TWILIO_AUTH: {'✅ SET' if TWILIO_AUTH else '❌ MISSING'}")
    print(f"   TWILIO_NUMBER: {TWILIO_NUMBER}")
    print(f"   OPENAI_API_KEY: {'✅ SET' if OPENAI_API_KEY else '❌ MISSING'}")
    print(f"   SARVAM_API_KEY: {'✅ SET' if SARVAM_API_KEY else '❌ MISSING'}")
    print(f"   Twilio Client Initialized: {'✅ YES' if twilio_client else '❌ NO'}")
    print("------------------------------------------------")
    
    # Run Scheduler
    t = Thread(target=run_scheduler, daemon=True)
    t.start()
    yield

# Initialize FastAPI
app = FastAPI(lifespan=lifespan)

# Add CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Static file serving for audio
from fastapi.responses import FileResponse

@app.get("/audio/{filename}")
async def serve_audio(filename: str):
    """Serve generated audio files."""
    filepath = os.path.join(os.path.dirname(__file__), filename)
    if os.path.exists(filepath):
        return FileResponse(filepath, media_type="audio/wav")
    return Response(content="Audio not found", status_code=404)

# ------------------ DATABASE SETUP ------------------
DB_NAME = "patients.db"

# ------------------ DATABASE SETUP ------------------
DB_NAME = "patients.db"

def setup_database():
    """Ensures the database tables exist."""
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    
    # Patients Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS patients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            dob TEXT,
            gender TEXT,
            email TEXT,
            contact_phone TEXT NOT NULL,
            address TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    
    # Prescriptions Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS prescriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            medicine TEXT NOT NULL,
            dosage TEXT NOT NULL,
            instruction TEXT,
            timings TEXT NOT NULL,    -- Comma separated (e.g. '09:00,14:00,20:00')
            start_date TEXT NOT NULL, -- Format: YYYY-MM-DD
            end_date TEXT NOT NULL,   -- Format: YYYY-MM-DD
            FOREIGN KEY (patient_id) REFERENCES patients (id)
        )
    """)

    # Call Logs Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS call_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            prescription_id INTEGER,
            call_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            scheduled_time TEXT NOT NULL, -- The specific scheduled slot (e.g. '09:00')
            call_date TEXT NOT NULL,      -- The date of the call (YYYY-MM-DD)
            status TEXT,
            FOREIGN KEY (patient_id) REFERENCES patients (id)
        )
    """)
    
    conn.commit()
    
    # Appointments Table (NEW)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_id INTEGER NOT NULL,
            doctor_name TEXT DEFAULT 'Dr. Smith',
            appointment_time TEXT NOT NULL,
            status TEXT DEFAULT 'confirmed',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (patient_id) REFERENCES patients (id)
        )
    """)
    conn.commit()
    conn.close()

def seed_database_interactive():
    """Interactively asks user for patient AND prescription data if DB is empty."""
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    
    # Check if patients empty
    cursor.execute("SELECT count(*) FROM patients")
    count = cursor.fetchone()[0]
    
    if count == 0:
        print("\n🔵 --- INITIAL SETUP ---")
        print("The database is empty. Please enter details for the Patient & Prescription.")
        
        # Patient Details
        print("\n--- Patient Details ---")
        f_name = input("First Name: ").strip() or "Abhishek"
        l_name = input("Last Name: ").strip() or "Kantala"
        phone = input("Phone Number: ").strip() or "7337458289"
        dob = input("DOB (YYYY-MM-DD): ").strip() or "2002-11-05"
        
        cursor.execute("""
            INSERT INTO patients (first_name, last_name, contact_phone, dob, gender, email, address)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (f_name, l_name, phone, dob, "Male", "", ""))
        patient_id = cursor.lastrowid
        
        # Prescription Details
        print("\n--- Prescription Details ---")
        medicine = input("Medicine Name: ").strip() or "Metformin"
        dosage = input("Dosage (e.g., 500mg): ").strip() or "500mg"
        instruction = input("Instruction (e.g., after food): ").strip() or "after food"
        
        # Duration & Timings
        from datetime import timedelta
        start_date_str = input("Start Date (YYYY-MM-DD) [Today]: ").strip() or datetime.now().strftime("%Y-%m-%d")
        duration = int(input("Duration (days) [7]: ").strip() or "7")
        
        try:
            start_date_obj = datetime.strptime(start_date_str, "%Y-%m-%d")
        except ValueError:
            try:
                # Fallback for DD-MM-YYYY
                start_date_obj = datetime.strptime(start_date_str, "%d-%m-%Y")
                # Normalize to YYYY-MM-DD for storage
                start_date_str = start_date_obj.strftime("%Y-%m-%d")
            except ValueError:
                print("⚠ Invalid format. Defaulting to Today.")
                start_date_obj = datetime.now()
                start_date_str = start_date_obj.strftime("%Y-%m-%d")

        end_date_obj = start_date_obj + timedelta(days=duration)
        end_date_str = end_date_obj.strftime("%Y-%m-%d")
        
        timings_input = input("Timings (comma separated, e.g. 09:00,14:00,20:00): ").strip() or "09:00,14:00,20:00"
        
        cursor.execute("""
            INSERT INTO prescriptions (patient_id, medicine, dosage, instruction, timings, start_date, end_date)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (patient_id, medicine, dosage, instruction, timings_input, start_date_str, end_date_str))
        
        conn.commit()
        print(f"✅ Setup Complete!")
        print(f"   Schedule: {timings_input}")
        print(f"   Period: {start_date_str} to {end_date_str}")
        print("-----------------------\n")
    else:
        print("✅ Database loaded successfully.")
    
    conn.close()

# Initialize tables on import
setup_database()

def get_db_connection():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn

# ------------------ SCHEDULER ------------------


def run_scheduler():
    """Background thread to check for reminders every minute."""
    print("⏰ Automatic Scheduler Started...")
    while True:
        try:
            now = datetime.now()
            current_time = now.strftime("%H:%M")
            today_str = now.strftime("%Y-%m-%d")
            
            conn = get_db_connection()
            # Fetch all prescriptions
            rows = conn.execute("""
                SELECT p.id as patient_id, p.first_name, p.last_name, p.contact_phone, 
                       rx.id as rx_id, rx.medicine, rx.dosage, rx.instruction, rx.timings, rx.start_date, rx.end_date
                FROM prescriptions rx
                JOIN patients p ON rx.patient_id = p.id
            """).fetchall()

            for row in rows:
                # 1. Check Date Range
                if not (row['start_date'] <= today_str <= row['end_date']):
                    continue
                    
                # 2. Check Time Window (within 30 mins after scheduled time)
                # timings stored as "09:00,14:00,20:00"
                scheduled_times = row['timings'].split(',')
                
                for t_str in scheduled_times:
                    try:
                        sched_time = datetime.strptime(f"{today_str} {t_str.strip()}", "%Y-%m-%d %H:%M")
                        time_diff = (now - sched_time).total_seconds() / 60 # difference in minutes
                        
                        # Check if within 30 minute window (0 to 30 mins late)
                        if 0 <= time_diff <= 30:
                            # Check if already called today for this time
                            log_check = conn.execute("""
                                SELECT id FROM call_logs 
                                WHERE prescription_id = ? AND call_date = ? AND scheduled_time = ?
                            """, (row['rx_id'], today_str, t_str.strip())).fetchone()
                            
                            if not log_check:
                                print(f"⏰ MATCH FOUND! Scheduled: {t_str}, Now: {current_time}. Triggering Call...")
                                
                                full_name = f"{row['first_name']} {row['last_name']}"
                                med_info = f"{row['medicine']} ({row['dosage']}) - {row['instruction']}"
                                
                                # Trigger Call
                                result = send_ai_call(row['contact_phone'], full_name, med_info)
                                
                                # Log the call
                                status = "success" if result and result.get("status") == "dispatched" else "failed"
                                conn.execute("""
                                    INSERT INTO call_logs (patient_id, prescription_id, scheduled_time, call_date, status)
                                    VALUES (?, ?, ?, ?, ?)
                                """, (row['patient_id'], row['rx_id'], t_str.strip(), today_str, status))
                                conn.commit()
                                
                    except ValueError:
                        continue

            conn.close()

        except Exception as e:
            print(f"Scheduler Error: {e}")
            
        # Wait for next minute
        time.sleep(60)

# ------------------ MODELS ------------------

# Pydantic model for creating a patient
class PatientCreate(BaseModel):
    first_name: str
    last_name: str
    dob: str
    gender: str
    email: Optional[str] = None
    contact_phone: str
    address: Optional[str] = None

# Pydantic model for reading a patient (matches DB)
class PatientResponse(PatientCreate):
    id: int
    created_at: str

class Prescription(BaseModel):
    medicine: str
    dosage: str
    instruction: str
    timings: List[str]

# Request only needs ID now
class ReminderRequest(BaseModel):
    patient_id: int
    prescription: Prescription
    reminder_modes: List[str]  # Moved here since it's per-reminder preference

# ------------------ LOGIC ------------------

def get_patient_by_id(patient_id: int):
    conn = get_db_connection()
    patient = conn.execute("SELECT * FROM patients WHERE id = ?", (patient_id,)).fetchone()
    conn.close()
    if not patient:
        return None
    return dict(patient)

def generate_llm_message(prescription: Prescription, patient: dict) -> str:
    """Generates a friendly reminder message using Groq API."""
    full_name = f"{patient['first_name']} {patient['last_name']}"
    
    try:
        completion = client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[
                {
                    "role": "system",
                    "content": "You are a helpful medical assistant. Generate a brief, friendly, and clear medication reminder message for a patient."
                },
                {
                    "role": "user",
                    "content": f"""
                    Patient Name: {full_name}
                    Medicine: {prescription.medicine}
                    Dosage: {prescription.dosage}
                    Instruction: {prescription.instruction}
                    
                    Write a short SMS/Notification message reminding them to take it now.
                    """
                }
            ],
            temperature=0.7,
            max_tokens=150,
        )
        return completion.choices[0].message.content.strip()
    except Exception as e:
        print(f"Error generating message: {e}")
        return f"Hello {full_name}, please take your {prescription.medicine} ({prescription.dosage}) - {prescription.instruction}."

# ------------------ ENDPOINTS ------------------

@app.get("/")
def read_root():
    return {"status": "running", "service": "AI Medication Reminder", "database": "connected"}

@app.post("/patients", response_model=PatientResponse)
def create_patient(patient: PatientCreate):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO patients (first_name, last_name, dob, gender, email, contact_phone, address)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (patient.first_name, patient.last_name, patient.dob, patient.gender, patient.email, patient.contact_phone, patient.address))
    conn.commit()
    new_id = cursor.lastrowid
    
    # Fetch back
    new_patient = conn.execute("SELECT * FROM patients WHERE id = ?", (new_id,)).fetchone()
    conn.close()
    
    return dict(new_patient)

@app.get("/patients")
def list_patients():
    conn = get_db_connection()
    patients = conn.execute("SELECT * FROM patients").fetchall()
    conn.close()
    return [dict(p) for p in patients]

@app.get("/patients/{patient_id}")
def read_patient(patient_id: int):
    patient = get_patient_by_id(patient_id)
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found")
    return patient

@app.get("/patients/{patient_id}/prescriptions")
def read_patient_prescriptions(patient_id: int):
    conn = get_db_connection()
    rows = conn.execute("SELECT * FROM prescriptions WHERE patient_id = ?", (patient_id,)).fetchall()
    conn.close()
    
    results = []
    for row in rows:
        rx = dict(row)
        if rx['timings']:
            rx['timings'] = [t.strip() for t in rx['timings'].split(',')]
        else:
            rx['timings'] = []
        results.append(rx)
        
    return results

# ------------------ VOICE AGENT (Twilio + Sarvam + OpenAI) ------------------
import base64
import io

def groq_stt(audio_url: str) -> str:
    """Converts speech to text using Groq Whisper (Faster)."""
    if not LLM_API_KEY:
        print("⚠ Groq API Key missing for STT")
        return ""
    
    try:
        # Twilio recording URLs need .wav appended
        if audio_url and not audio_url.endswith('.wav'):
            audio_url = audio_url + '.wav'
        
        print(f"🎙️ Groq STT (Whisper): Downloading audio from {audio_url}")
        
        # Download audio (Fast timeout)
        audio_response = requests.get(audio_url, auth=(TWILIO_SID, TWILIO_AUTH), timeout=10)
        
        if audio_response.status_code != 200:
            print(f"   Failed to download audio: {audio_response.status_code}")
            return ""
            
        if len(audio_response.content) < 100:
            print(f"   Audio file too small")
            return ""
            
        print(f"   Sending to Groq Whisper...")
        
        # Use existing Groq client
        transcription = client.audio.transcriptions.create(
            file=("audio.wav", audio_response.content),
            model="distil-whisper-large-v3-en",
            response_format="json",
            language="en"
        )
        
        text = transcription.text
        print(f"   Groq Transcript: '{text}'")
        return text
        
    except Exception as e:
        print(f"Groq STT Error: {e}")
        return ""

# Kept for reference, but unused
def sarvam_stt(audio_url: str) -> str:
    """Converts speech to text using Sarvam AI."""
    if not SARVAM_API_KEY:
        print("⚠ Sarvam API Key missing")
        return ""
    
    try:
        # Twilio recording URLs need .wav appended to get the actual audio file
        if audio_url and not audio_url.endswith('.wav'):
            audio_url = audio_url + '.wav'
        
        print(f"🎙️ Sarvam STT: Downloading audio from {audio_url}")
        
        # Download the audio file from Twilio (reduced timeout for faster failure)
        audio_response = requests.get(audio_url, auth=(TWILIO_SID, TWILIO_AUTH), timeout=10)
        print(f"   Audio download status: {audio_response.status_code}, size: {len(audio_response.content)} bytes")
        
        if audio_response.status_code != 200:
            print(f"   Failed to download audio: {audio_response.status_code}")
            return ""
        
        if len(audio_response.content) < 100:
            print(f"   Audio file too small, likely empty")
            return ""
        
        # Send to Sarvam AI STT
        files = {
            'file': ('audio.wav', io.BytesIO(audio_response.content), 'audio/wav')
        }
        data = {
            'language_code': 'en-IN',
            'model': 'saarika:v2.5'
        }
        
        print(f"   Sending to Sarvam STT API...")
        r = requests.post(
            "https://api.sarvam.ai/speech-to-text",
            headers={"api-subscription-key": SARVAM_API_KEY},
            files=files,
            data=data,
            timeout=15  # Reduced for faster response
        )
        
        print(f"   Sarvam STT Response: {r.status_code}")
        if r.status_code != 200:
            print(f"   STT API Error ({r.status_code}): {r.text}")
            return ""
            
        result = r.json()
        transcript = result.get("transcript", "")
        print(f"   Transcript: '{transcript}'")
        return transcript
        
    except Exception as e:
        print(f"Sarvam STT Error: {e}")
        return ""

def sarvam_tts(text: str) -> str:
    """Converts text to speech using Sarvam AI with Indian accent. Returns base64 audio."""
    if not SARVAM_API_KEY:
        print("⚠ Sarvam API Key missing")
        return None
    
    try:
        print(f"🔊 Sarvam TTS: Converting text to speech")
        
        payload = {
            "inputs": [text],
            "target_language_code": "en-IN"
        }
        
        r = requests.post(
            "https://api.sarvam.ai/text-to-speech",
            headers={
                "api-subscription-key": SARVAM_API_KEY,
                "Content-Type": "application/json"
            },
            json=payload
        )
        
        print(f"   Sarvam TTS Response: {r.status_code}")
        
        if r.status_code == 200:
            result = r.json()
            audios = result.get("audios", [])
            if audios:
                # Return base64 audio data
                return audios[0]
        
        print(f"   TTS Error: {r.text}")
        return None
        
    except Exception as e:
        print(f"Sarvam TTS Error: {e}")
        return None

def serve_sarvam_audio(base64_audio: str) -> str:
    """Saves base64 audio and returns a URL to serve it."""
    if not base64_audio:
        return None
    
    try:
        # Decode and save to temp file
        audio_data = base64.b64decode(base64_audio)
        import uuid
        filename = f"audio_{uuid.uuid4().hex[:8]}.wav"
        filepath = os.path.join(os.path.dirname(__file__), filename)
        
        with open(filepath, 'wb') as f:
            f.write(audio_data)
        
        # Return URL via ngrok
        audio_url = f"{BASE_URL}/audio/{filename}"
        print(f"   Audio saved: {audio_url}")
        return audio_url
        
    except Exception as e:
        print(f"Audio save error: {e}")
        return None

def medical_llm(text: str):
    """Generates medical assistant response using Groq (Llama 3)."""
    if not client:
        return "I apologize, but my medical logic engine is currently unavailable."
    
    prompt = f"""
    You are a polite and empathetic medical assistant.
    The patient just said: "{text}"
    
    Rules:
    - No diagnosis
    - No prescription
    - Suggest doctor if severe
    - Keep it brief and friendly.
    """
    try:
        res = client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.6,
            max_tokens=150
        )
        return res.choices[0].message.content
    except Exception as e:
        print(f"Groq Error: {e}")
        return "I'm sorry, I'm having trouble processing that right now. Please consult with your doctor."

# Store call context for personalized messages
call_context = {}

def send_ai_call(phone_number: str, patient_name: str, prescription_text: str):
    """
    Triggers an interactive AI call using Twilio.
    """
    print(f"🔍 send_ai_call called: phone={phone_number}, name={patient_name}")
    print(f"   twilio_client: {twilio_client is not None}, TWILIO_NUMBER: {TWILIO_NUMBER}, BASE_URL: {BASE_URL}")
    
    if not twilio_client or not TWILIO_NUMBER or not BASE_URL:
        print("⚠ SKIPPING CALL: Twilio config or BASE_URL missing.")
        return {"status": "skipped", "reason": "Config missing"}

    # Ensure E.164 format (Default to India +91 if missing)
    if not phone_number.startswith("+"):
        phone_number = f"+91{phone_number}"
    
    print(f"📞 Initiating Twilio Interactive Call to {phone_number}...")
    
    # Store context for this call
    call_context[phone_number] = {
        "patient_name": patient_name,
        "prescription_text": prescription_text
    }
    
    try:
        # URL encode the phone number to avoid issues with + sign
        from urllib.parse import quote
        encoded_phone = quote(phone_number, safe='')
        webhook_url = f"{BASE_URL}/voice-v2?phone={encoded_phone}"
        print(f"   Webhook URL: {webhook_url}")
        
        call = twilio_client.calls.create(
            to=phone_number,
            from_=TWILIO_NUMBER,
            url=webhook_url
        )
        print(f"✅ Call Dispatched! CID: {call.sid}")
        return {"status": "dispatched", "call_id": call.sid}
    except Exception as e:
        print(f"❌ Failed to make call: {e}")
        return {"status": "error", "error": str(e)}

# ------------------ APPOINTMENT & SMS HELPERS ------------------

def send_sms_notification(to_number: str, message_body: str):
    """Sends an SMS using Twilio."""
    try:
        if not twilio_client: return False
        message = twilio_client.messages.create(
            body=message_body,
            from_=TWILIO_NUMBER,
            to=to_number
        )
        print(f"✅ SMS Sent to {to_number}: {message.sid}")
        return True
    except Exception as e:
        print(f"❌ SMS Failed: {e}")
        return False

def book_appointment_logic(patient_name: str, phone_number: str):
    """Books an appointment in DB and sends SMS confirmation."""
    try:
        conn = sqlite3.connect('patients.db')
        cursor = conn.cursor()
        
        # Find patient ID
        patient = cursor.execute("SELECT id FROM patients WHERE contact_phone = ?", (phone_number,)).fetchone()
        if not patient:
            print("❌ Patient not found for booking.")
            conn.close()
            return None
            
        patient_id = patient[0]
        
        # Book for "Tomorrow at 10 AM" (Simplified logic)
        from datetime import datetime, timedelta
        tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d 10:00 AM")
        
        cursor.execute("""
            INSERT INTO appointments (patient_id, appointment_time)
            VALUES (?, ?)
        """, (patient_id, tomorrow))
        conn.commit()
        conn.close()
        
        # Send SMS
        msg = f"Appointment Confirmed: {patient_name}, your appointment with Dr. Smith is scheduled for {tomorrow}."
        send_sms_notification(phone_number, msg)
        
        return tomorrow
    except Exception as e:
        print(f"❌ Booking Failed: {e}")
        return None

@app.post("/voice-v2")
async def voice_v2(request: Request, phone: str = None, name: str = None, medication: str = None):
    """Initial TwiML response (V2) - greets and records patient's voice."""
    print(f"📥 /voice-v2 called with phone: {phone}, name: {name}, medication: {medication}")
    vr = VoiceResponse()
    
    # Get patient context
    from urllib.parse import unquote
    decoded_phone = unquote(phone) if phone else None
    context = call_context.get(decoded_phone, {}) or call_context.get(phone, {})
    print(f"   Context found: {context}")
    
    # Priority: Query Params (fresh) > Context (stale) > Defaults
    patient_name = name or context.get("patient_name") or "Patient"
    prescription_text = medication or context.get("prescription_text") or "your medication"
    
    # Greeting with medication reminder
    greeting_text = f"Hello {patient_name}. This is your medication reminder. Please take {prescription_text} now. How are you feeling today? Please speak after the beep."
    vr.say(greeting_text, voice="Polly.Aditi", language="en-IN")
    
    # Record patient's voice for STT processing
    # Adjusted parameters to ensure better recording
    from urllib.parse import quote
    encoded_phone = quote(phone) if phone else ""
    encoded_name = quote(patient_name) if patient_name else ""
    encoded_med = quote(prescription_text) if prescription_text else ""
    
    vr.record(
        action=f"{BASE_URL}/process-voice?phone={encoded_phone}&name={encoded_name}&medication={encoded_med}",
        method="POST",
        max_length=30,           # Increased max length
        timeout=2,               # REDUCED TO 2s FOR FASTER TURN-TAKING
        play_beep=True,
        transcribe=False,
        trim="trim-silence"      # Trim silence to reduce file size & download time
    )
    
    # If no recording, remind and end
    vr.say("I didn't hear anything. Please take your medication and stay healthy. Goodbye!", voice="Polly.Aditi", language="en-IN")
    vr.hangup()
    
    return Response(content=str(vr), media_type="application/xml")

@app.post("/process-voice")
async def process_voice(request: Request, phone: str = None, name: str = None, medication: str = None):
    """Process patient's voice recording: STT -> LLM -> TTS response -> continue conversation."""
    data = await request.form()
    recording_url = data.get("RecordingUrl", "")
    recording_status = data.get("RecordingStatus", "")
    recording_duration = data.get("RecordingDuration", "0")
    
    print(f"\n{'='*60}")
    print(f"🎙️ /process-voice CALLED")
    print(f"   Recording URL: {recording_url}")
    print(f"   Recording Status: {recording_status}")
    print(f"   Recording Duration: {recording_duration}s")
    print(f"   Phone: {phone}, Name: {name}, Medication: {medication}")
    print(f"{'='*60}")
    
    vr = VoiceResponse()
    
    # Get patient context
    from urllib.parse import unquote, quote
    decoded_phone = unquote(phone) if phone else None
    context = call_context.get(decoded_phone, {}) or call_context.get(phone, {})
    
    # Priority: Query Params (fresh) > Context (stale) > Defaults
    patient_name = name or context.get("patient_name") or "there"
    
    # Encode for next recursion
    encoded_phone = quote(phone) if phone else ""
    encoded_name = quote(patient_name) if patient_name else ""
    encoded_med = quote(medication) if medication else ""
    
    # Check for empty or too-short recording
    try:
        duration = int(recording_duration)
    except:
        duration = 0
    
    if not recording_url or duration < 1:
        print(f"   ⚠ No valid recording (duration={duration}s)")
        vr.say(f"I didn't hear anything, {patient_name}. Please speak after the beep.", voice="Polly.Aditi", language="en-IN")
        vr.record(
            action=f"{BASE_URL}/process-voice?phone={encoded_phone}&name={encoded_name}&medication={encoded_med}",
            method="POST",
            max_length=30,
            timeout=10,
            play_beep=True,
            transcribe=False,
            trim="do-not-trim"
        )
        vr.say("Goodbye!", voice="Polly.Aditi", language="en-IN")
        vr.hangup()
        return Response(content=str(vr), media_type="application/xml")
    
    # Transcribe with Sarvam STT
    t0 = time.time()
    # Transcribe with Groq STT (Faster) -> Fallback to Sarvam (Reliable)
    t0 = time.time()
    print(f"   📝 Calling Groq STT...")
    transcript = groq_stt(recording_url)
    
    if not transcript or len(transcript.strip()) == 0:
        print(f"   ⚠ Groq STT empty/failed. Fallback to Sarvam STT...")
        transcript = sarvam_stt(recording_url)
    t1 = time.time()
    print(f"   📝 Transcript Result: '{transcript}' (Took {t1-t0:.2f}s)")
    
    if transcript and len(transcript.strip()) > 1:
        # Check if patient wants to end the call
        bye_words = ["bye", "goodbye", "thank you", "thanks", "no", "nothing", "that's all", "done"]
        if any(word in transcript.lower() for word in bye_words):
            print(f"   👋 Patient said goodbye, ending call")
            vr.say(f"Thank you {patient_name}. Take care and stay healthy. Goodbye!", voice="Polly.Aditi", language="en-IN")
            vr.hangup()
            return Response(content=str(vr), media_type="application/xml")

        # Check for "Book Appointment" Intent
        booking_keywords = ["book", "appointment", "doctor", "schedule", "yes please", "yes book"]
        if ("book" in transcript.lower() or "appointment" in transcript.lower() or "doctor" in transcript.lower()):
            print("📅 Booking Intent Detected!")
            
            # Trigger Booking
            appt_time = book_appointment_logic(patient_name, decoded_phone or phone)
            
            if appt_time:
                response_text = f"I have booked an appointment for you with Doctor Smith for {appt_time}. I've sent you an S M S confirmation."
                vr.say(response_text, voice="Polly.Aditi", language="en-IN")
                
                # Ask if anything else
                vr.say("Is there anything else?", voice="Polly.Aditi", language="en-IN")
                
                # Encode params for recursion
                encoded_phone = quote(phone) if phone else ""
                encoded_name = quote(name) if name else ""
                encoded_med = quote(medication) if medication else ""
                
                vr.record(
                    action=f"{BASE_URL}/process-voice?phone={encoded_phone}&name={encoded_name}&medication={encoded_med}",
                    method="POST",
                    max_length=30,
                    timeout=2,
                    play_beep=True,
                    transcribe=False,
                    trim="trim-silence"
                )
                return Response(content=str(vr), media_type="application/xml")
        
        # Generate AI response
        print(f"   🤖 Calling Groq LLM...")
        t2 = time.time()
        reply = generate_voice_response(transcript, patient_name)
        t3 = time.time()
        print(f"   🤖 AI Response: '{reply}' (Took {t3-t2:.2f}s)")
        
        # Speak the response
        vr.say(reply, voice="Polly.Aditi", language="en-IN")
        
        # Continue the conversation - wait for more input
        vr.say("Is there anything else?", voice="Polly.Aditi", language="en-IN")
        vr.record(
            action=f"{BASE_URL}/process-voice?phone={encoded_phone}&name={encoded_name}&medication={encoded_med}",
            method="POST",
            max_length=30,
            timeout=2,            # REDUCED TO 2s FOR FASTER TURN-TAKING
            play_beep=True,
            transcribe=False,
            trim="trim-silence"   # Trim silence to reduce file size & download time
        )
        
        # This only executes if recording times out (patient doesn't speak)
        vr.say(f"Alright {patient_name}, take care! Goodbye!", voice="Polly.Aditi", language="en-IN")
    else:
        print(f"   ⚠ STT returned empty transcript")
        vr.say("I didn't catch that. Could you please repeat?", voice="Polly.Aditi", language="en-IN")
        vr.record(
            action=f"{BASE_URL}/process-voice?phone={encoded_phone}&name={encoded_name}&medication={encoded_med}",
            method="POST",
            max_length=30,
            timeout=2,            # REDUCED TO 2s FOR FASTER TURN-TAKING
            play_beep=True,
            transcribe=False,
            trim="trim-silence"   # Trim silence to reduce file size & download time
        )
        vr.say("No worries. Take your medication and stay healthy. Goodbye!", voice="Polly.Aditi", language="en-IN")
    
    # Note: No vr.hangup() here - only hangup when patient says goodbye
    total_time = time.time() - t0
    print(f"   ✅ Returning TwiML response (Total processing time: {total_time:.2f}s)")
    return Response(content=str(vr), media_type="application/xml")

@app.post("/speech-response")
async def speech_response(request: Request, phone: str = None):
    """Legacy endpoint for Gather-based speech response."""
    data = await request.form()
    speech_result = data.get("SpeechResult", "")
    digits = data.get("Digits", "")
    
    print(f"🎙️ Speech received: {speech_result}, Digits: {digits}")
    
    vr = VoiceResponse()
    
    from urllib.parse import unquote
    decoded_phone = unquote(phone) if phone else None
    context = call_context.get(decoded_phone, {}) or call_context.get(phone, {})
    patient_name = context.get("patient_name", "there")
    
    if speech_result:
        reply = generate_voice_response(speech_result, patient_name)
        vr.say(reply, voice="Polly.Aditi", language="en-IN")
        vr.say("Thank you. Take care and stay healthy. Goodbye!", voice="Polly.Aditi", language="en-IN")
    else:
        vr.say("I didn't catch that. Please take your medication as prescribed. Goodbye!", voice="Polly.Aditi", language="en-IN")
    
    vr.hangup()
    return Response(content=str(vr), media_type="application/xml")

@app.post("/followup")
async def followup(request: Request, phone: str = None):
    """Handles follow-up conversation."""
    data = await request.form()
    speech_result = data.get("SpeechResult", "")
    
    print(f"🎙️ Follow-up speech: {speech_result}")
    
    vr = VoiceResponse()
    
    from urllib.parse import unquote
    decoded_phone = unquote(phone) if phone else None
    context = call_context.get(decoded_phone, {}) or call_context.get(phone, {})
    patient_name = context.get("patient_name", "there")
    
    if speech_result and speech_result.lower() not in ["no", "nothing", "no thanks", "bye", "goodbye"]:
        reply = generate_voice_response(speech_result, patient_name)
        vr.say(reply, voice="alice")
    
    vr.say("Thank you for your time. Take care and stay healthy. Goodbye!", voice="alice")
    vr.hangup()
    return Response(content=str(vr), media_type="application/xml")

def generate_voice_response(patient_speech: str, patient_name: str) -> str:
    """Generate an intelligent voice response using Groq (Llama 3)."""
    if not client:
        # Fallback response
        speech_lower = patient_speech.lower()
        if any(word in speech_lower for word in ["yes", "taken", "done", "already"]):
            return f"Great job, {patient_name}! Thank you for taking your medication on time."
        elif any(word in speech_lower for word in ["no", "not yet", "later", "forgot"]):
            return f"Please remember to take your medication soon, {patient_name}. It's important for your health."
        else:
            return f"I understand, {patient_name}. Please make sure to take your medication as prescribed."
    
    prompt = f"""
    You are a friendly and caring medical assistant on a phone call.
    The patient named {patient_name} just said: "{patient_speech}"
    
    Generate a brief, empathetic voice response (1-2 sentences max).
    Rules:
    - Be warm and supportive
    - If they said they took the medicine, congratulate them
    - If they haven't taken it, gently remind them
    - Never give medical advice or diagnoses
    - Keep it conversational and natural for a phone call
    """
    
    try:
        res = client.chat.completions.create(
            model="llama-3.1-8b-instant",  # Faster model for lower latency
            messages=[{"role": "user", "content": prompt}],
            max_tokens=80,  # Reduced for faster generation
            temperature=0.7
        )
        raw_response = res.choices[0].message.content.strip()
        
        # Sanitize for voice output
        # Remove quotes, asterisks, markdown formatting
        clean_response = raw_response.replace('"', '').replace("'", "").replace('*', '').replace('_', '')
        # Remove any "Sure!" or "Of course!" preambles
        for preamble in ["Sure!", "Of course!", "Absolutely!", "Certainly!"]:
            if clean_response.startswith(preamble):
                clean_response = clean_response[len(preamble):].strip()
        
        # Limit to ~200 chars for voice brevity
        if len(clean_response) > 200:
            clean_response = clean_response[:200].rsplit(' ', 1)[0] + '.'
        
        print(f"   Sanitized Response: '{clean_response}'")
        return clean_response
    except Exception as e:
        print(f"Groq Error: {e}")
        return f"Thank you for letting me know, {patient_name}. Please take care of yourself."

@app.post("/response")
async def response(request: Request):
    """Handles the patient's digit response (legacy)."""
    data = await request.form()
    digit = data.get("Digits", "")
    
    vr = VoiceResponse()
    
    if digit == "1":
        vr.say("Great! Thank you for taking your medication. Stay healthy. Goodbye!", voice="alice")
    elif digit == "2":
        vr.say("Please remember to take your medication as soon as possible. It's important for your health. Goodbye!", voice="alice")
    else:
        vr.say("We didn't understand your response. Please take your medication and stay healthy. Goodbye!", voice="alice")
    
    vr.hangup()
    return Response(content=str(vr), media_type="application/xml")

@app.post("/process")
async def process(request: Request):
    """Processes the caller's recording and responds."""
    data = await request.form()
    recording_url = data.get("RecordingUrl")

    if recording_url:
        text = sarvam_stt(recording_url)
        reply = medical_llm(text)
        audio_url = sarvam_tts(reply)

        vr = VoiceResponse()
        if audio_url:
            vr.play(audio_url)
        else:
            vr.say(reply)
        
        # Allow for further interaction
        vr.say("Is there anything else I can help you with? Please speak after the beep.")
        vr.record(action="/process", maxLength=10, playBeep=True)
        return Response(content=str(vr), media_type="application/xml")
    
    # If no recording, just wait/hangup
    vr = VoiceResponse()
    vr.say("I didn't hear anything. Take care and goodbye.")
    vr.hangup()
    return Response(content=str(vr), media_type="application/xml")

@app.post("/trigger-send")
def trigger_send(request: ReminderRequest):
    # 1. Fetch Patient from DB
    patient = get_patient_by_id(request.patient_id)
    if not patient:
        raise HTTPException(status_code=404, detail="Patient not found. Please create one first.")

    # 2. Generate Message (for Text/Logs)
    message = generate_llm_message(request.prescription, patient)
    
    response_data = {
        "status": "processed",
        "recipient": f"{patient['first_name']} {patient['last_name']}",
        "content": message,  # Required for Frontend TTS
        "actions": []
    }

    # 3. Handle Modes
    full_name = f"{patient['first_name']} {patient['last_name']}"
    med_details = f"{request.prescription.medicine} ({request.prescription.dosage}) - {request.prescription.instruction}"

    if "notification" in request.reminder_modes:
        print(f"📩 SENDING TEXT to {patient['contact_phone']}: {message}")
        response_data["actions"].append({"type": "sms", "status": "simulated", "content": message})

    if "call" in request.reminder_modes:
        call_result = send_ai_call(patient['contact_phone'], full_name, med_details)
        response_data["actions"].append({"type": "call", "status": "dispatched", "details": call_result})

    return response_data

# ------------------ RUNNER ------------------
if __name__ == "__main__":
    import uvicorn
    # Check for inputs
    seed_database_interactive()
    # Run server on port 8000
    uvicorn.run(app, host="0.0.0.0", port=8001)
