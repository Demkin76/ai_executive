"""Exercise the optional audio decoder with real bytes; no model/network required."""
import io,wave
import pytest

def test_optional_local_audio_decoder_accepts_real_wav():
    pytest.importorskip('faster_whisper')
    from faster_whisper.audio import decode_audio
    audio=io.BytesIO()
    with wave.open(audio,'wb') as wav:
        wav.setnchannels(1);wav.setsampwidth(2);wav.setframerate(16000)
        wav.writeframes(b'\x00\x00'*16000)
    audio.seek(0)
    samples=decode_audio(audio)
    assert len(samples)==16000 and str(samples.dtype)=='float32'
