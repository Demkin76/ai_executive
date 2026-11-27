"""Optional local Piper process. No network, microphone or shell commands."""
import audioop
import sys
from piper import PiperVoice


def main():
    voice = PiperVoice.load(sys.argv[1])
    text = sys.stdin.read(501)
    if not text.strip() or len(text) > 500:
        raise ValueError('Speech length')
    result = bytearray()
    state = None
    for chunk in voice.synthesize(text):
        if chunk.sample_width != 2 or chunk.sample_channels != 1:
            raise ValueError('Expected mono PCM16')
        pcm, state = audioop.ratecv(chunk.audio_int16_bytes, 2, 1, chunk.sample_rate, 24000, state)
        result.extend(pcm)
        if len(result) > 30 * 48000:
            raise ValueError('Speech exceeds 30 seconds')
    sys.stdout.buffer.write(result)


if __name__ == '__main__':
    main()
