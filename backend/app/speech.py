"""Replaceable local STT and compatible STT/TTS transports, with explicit consent."""
import os,tempfile,time
import httpx
from .config import settings
from .integrations import config_for,validate_endpoint,NotConfigured
from .models import Usage

def configuration(db,pid):
    try: return config_for(db,pid,'speech')
    except NotConfigured: return {'provider':'local','stt_model':settings().stt_model}

def external(cfg):
    if not settings().speech_external_data_consent: raise NotConfigured('Передача аудио и текста внешнему речевому сервису выключена на сервере')
    validate_endpoint(cfg.get('base_url',''))
    return cfg['base_url'].rstrip('/'),{'Authorization':'Bearer '+cfg.get('api_key','')}

def transcribe(db,pid,filename,content):
    cfg=configuration(db,pid);started=time.monotonic();model=cfg.get('stt_model') or settings().stt_model
    if not model: raise NotConfigured('Укажите STT-модель в настройках речи или STT_MODEL на сервере')
    cost=None
    if cfg.get('provider','local')=='local':
        if not os.path.isdir(model): raise NotConfigured('Каталог локальной STT-модели не найден. Загрузите модель по инструкции.')
        try: from faster_whisper import WhisperModel
        except ImportError as exc: raise NotConfigured('Установите зависимости из backend/requirements-stt.txt') from exc
        from av.error import FFmpegError
        with tempfile.NamedTemporaryFile(suffix='.audio',delete=False) as f: f.write(content);path=f.name
        try:
            segments,info=WhisperModel(model,device='cpu',compute_type='int8',local_files_only=True).transcribe(path,language='ru')
            text='\n'.join(f'[{s.start:.1f}] {s.text}' for s in segments)
        except TypeError as exc:
            if 'metadata_errors' in str(exc): raise NotConfigured('Несовместимая версия аудиобиблиотеки. Установите закреплённые зависимости из backend/requirements-stt.txt и перезапустите API.') from exc
            raise
        except FFmpegError as exc:
            raise ValueError('Аудиофайл не удалось прочитать. Проверьте запись или загрузите WAV/MP3/M4A.') from exc
        finally: os.unlink(path)
    else:
        base,headers=external(cfg)
        response=httpx.post(base+'/audio/transcriptions',headers=headers,files={'file':(os.path.basename(filename),content)},data={'model':model,'language':'ru','response_format':'json'},timeout=180)
        response.raise_for_status();result=response.json();text=result.get('text','')
        duration=result.get('duration')
        if duration is not None and cfg.get('stt_price_minute') is not None: cost=float(duration)/60*float(cfg['stt_price_minute'])
    if not text.strip(): raise ValueError('Речь не распознана; проверьте запись')
    db.add(Usage(profile_id=pid,model=model,purpose='stt',duration_ms=int((time.monotonic()-started)*1000),cost=cost))
    return text

def synthesize(db,pid,text):
    cfg=configuration(db,pid)
    if cfg.get('provider')!='compatible' or not cfg.get('tts_model'): raise NotConfigured('Настройте совместимый TTS endpoint и модель в разделе «Речь»')
    base,headers=external(cfg);started=time.monotonic()
    body={'model':cfg['tts_model'],'voice':cfg.get('voice','alloy'),'input':text,'response_format':'mp3'}
    with httpx.stream('POST',base+'/audio/speech',headers=headers,json=body,timeout=90) as response:
        response.raise_for_status();audio=bytearray()
        for chunk in response.iter_bytes():
            audio.extend(chunk)
            if len(audio)>20*1024*1024: raise ValueError('Ответ TTS превышает 20 МБ')
    if not audio: raise ValueError('Провайдер вернул пустое аудио')
    cost=len(text)/1000000*float(cfg['tts_price_million']) if cfg.get('tts_price_million') is not None else None
    db.add(Usage(profile_id=pid,model=cfg['tts_model'],purpose='tts',duration_ms=int((time.monotonic()-started)*1000),cost=cost))
    return bytes(audio)
