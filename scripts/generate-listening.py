"""Generate the two Part 2 MP3s for a scheduled round JSON file."""

import argparse
import ctypes
import json
import os
import tempfile
import wave
from pathlib import Path

FLITE_LIBS = (
    "/usr/lib/x86_64-linux-gnu/libflite.so.2.2",
    "/usr/lib/x86_64-linux-gnu/libflite_usenglish.so.2.2",
    "/usr/lib/x86_64-linux-gnu/libflite_cmulex.so.2.2",
    "/usr/lib/x86_64-linux-gnu/libflite_cmu_us_slt.so.2.2",
    "/usr/lib/x86_64-linux-gnu/libflite_cmu_us_rms.so.2.2",
)
LAME_LIB = "/usr/lib/x86_64-linux-gnu/libmp3lame.so.0"


def format_part2_lines(question):
    labels = ("Ay", "B", "C")
    return [
        question["prompt"],
        *(f"{label}. {text}" for label, text in zip(labels, question["options"], strict=True)),
    ]


def can_use_kokoro(cache_dir):
    if not (cache_dir / "kokoro.onnx").is_file() or not (cache_dir / "voices.bin").is_file():
        return False
    try:
        import kokoro_onnx  # noqa: F401
        import lameenc  # noqa: F401
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
    except ImportError:
        return False
    return True


def make_kokoro_encoder(cache_dir):
    import lameenc
    import numpy as np
    import onnxruntime as ort
    from kokoro_onnx import Kokoro

    class KokoroSession(ort.InferenceSession):
        def run(self, output_names, input_feed, run_options=None):
            # The quantized v1.0 export takes float32 speed and returns batched audio.
            feed = {**input_feed, "speed": input_feed["speed"].astype(np.float32)}
            outputs = super().run(output_names, feed, run_options)
            outputs[0] = outputs[0].reshape(-1)
            return outputs

    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    session = KokoroSession(
        str(cache_dir / "kokoro.onnx"),
        sess_options=options,
        providers=["CPUExecutionProvider"],
    )
    kokoro = Kokoro.from_session(session, str(cache_dir / "voices.bin"))

    def encode_question(question, round_number):
        rate = 24000
        british = round_number % 3 == 0
        voices = ("bf_emma", "bm_george") if british else ("af_heart", "am_michael")
        language = "en-gb" if british else "en-us"
        lines = format_part2_lines(question)
        chunks = [np.zeros(rate // 10, dtype=np.float32)]
        for i, line in enumerate(lines):
            samples, sample_rate = kokoro.create(line, voice=voices[i > 0], speed=1.0, lang=language)
            if sample_rate != rate or len(samples) < rate * 0.3 or not np.isfinite(samples).all():
                raise ValueError(f"Invalid generated speech for {line!r}")
            chunks.extend((samples, np.zeros(int(rate * (0.8 if i == 0 else 0.45)), dtype=np.float32)))

        pcm = (np.clip(np.concatenate(chunks), -1, 1) * 32767).astype("<i2")
        encoder = lameenc.Encoder()
        encoder.set_bit_rate(40)
        encoder.set_in_sample_rate(rate)
        encoder.set_channels(1)
        encoder.set_quality(2)
        return encoder.encode(pcm.tobytes()) + encoder.flush()

    return encode_question


def make_flite_encoder():
    flite = ctypes.CDLL(FLITE_LIBS[0], mode=ctypes.RTLD_GLOBAL)
    ctypes.CDLL(FLITE_LIBS[1], mode=ctypes.RTLD_GLOBAL)
    ctypes.CDLL(FLITE_LIBS[2], mode=ctypes.RTLD_GLOBAL)
    flite_slt = ctypes.CDLL(FLITE_LIBS[3], mode=ctypes.RTLD_GLOBAL)
    flite_rms = ctypes.CDLL(FLITE_LIBS[4], mode=ctypes.RTLD_GLOBAL)

    flite.flite_init.argtypes = []
    flite.flite_init.restype = ctypes.c_int
    flite.flite_init()

    # Explicitly set restype to c_void_p so 64-bit pointers are never truncated.
    flite_slt.register_cmu_us_slt.argtypes = [ctypes.c_char_p]
    flite_slt.register_cmu_us_slt.restype = ctypes.c_void_p
    flite_rms.register_cmu_us_rms.argtypes = [ctypes.c_char_p]
    flite_rms.register_cmu_us_rms.restype = ctypes.c_void_p

    voice_prompt = flite_slt.register_cmu_us_slt(None)
    voice_option = flite_rms.register_cmu_us_rms(None)
    if not voice_prompt or not voice_option:
        raise RuntimeError("Failed to register Flite voices")

    flite.flite_text_to_wave.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
    flite.flite_text_to_wave.restype = ctypes.c_void_p
    flite.cst_wave_save_riff.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    flite.cst_wave_save_riff.restype = ctypes.c_int
    flite.delete_wave.argtypes = [ctypes.c_void_p]
    flite.delete_wave.restype = None

    lame = ctypes.CDLL(LAME_LIB)
    lame.lame_init.argtypes = []
    lame.lame_init.restype = ctypes.c_void_p
    lame.lame_set_in_samplerate.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lame.lame_set_in_samplerate.restype = ctypes.c_int
    lame.lame_set_num_channels.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lame.lame_set_num_channels.restype = ctypes.c_int
    lame.lame_set_brate.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lame.lame_set_brate.restype = ctypes.c_int
    lame.lame_set_quality.argtypes = [ctypes.c_void_p, ctypes.c_int]
    lame.lame_set_quality.restype = ctypes.c_int
    lame.lame_init_params.argtypes = [ctypes.c_void_p]
    lame.lame_init_params.restype = ctypes.c_int
    lame.lame_encode_buffer.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_short),
        ctypes.POINTER(ctypes.c_short),
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_ubyte),
        ctypes.c_int,
    ]
    lame.lame_encode_buffer.restype = ctypes.c_int
    lame.lame_encode_flush.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_ubyte),
        ctypes.c_int,
    ]
    lame.lame_encode_flush.restype = ctypes.c_int
    lame.lame_close.argtypes = [ctypes.c_void_p]
    lame.lame_close.restype = ctypes.c_int

    def synth_pcm(text, voice):
        wave_ptr = flite.flite_text_to_wave(text.encode("utf-8"), voice)
        if not wave_ptr:
            raise ValueError(f"Flite failed to synthesize speech for {text!r}")
        fd, tmp_name = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            rc = flite.cst_wave_save_riff(wave_ptr, tmp_name.encode("utf-8"))
            if rc != 0:
                raise ValueError(f"Failed to save Flite wave for {text!r} (rc={rc})")
            with wave.open(tmp_name, "rb") as wf:
                rate = wf.getframerate()
                if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or rate <= 0:
                    raise ValueError(f"Unexpected Flite WAV format for {text!r}: {wf.getparams()}")
                pcm = wf.readframes(wf.getnframes())
            return pcm, rate
        finally:
            flite.delete_wave(wave_ptr)
            try:
                os.unlink(tmp_name)
            except OSError:
                pass

    def encode_mp3(pcm_bytes, rate):
        gfp = lame.lame_init()
        if not gfp:
            raise RuntimeError("lame_init failed")
        try:
            lame.lame_set_in_samplerate(gfp, rate)
            lame.lame_set_num_channels(gfp, 1)
            lame.lame_set_brate(gfp, 48)
            lame.lame_set_quality(gfp, 2)
            if lame.lame_init_params(gfp) < 0:
                raise RuntimeError("lame_init_params failed")
            num_samples = len(pcm_bytes) // 2
            samples = (ctypes.c_short * num_samples).from_buffer_copy(pcm_bytes)
            buf_size = int(1.25 * num_samples + 7200)
            mp3_buf = (ctypes.c_ubyte * buf_size)()
            written = lame.lame_encode_buffer(gfp, samples, samples, num_samples, mp3_buf, buf_size)
            if written < 0:
                raise RuntimeError(f"lame_encode_buffer failed (rc={written})")
            flush_buf = (ctypes.c_ubyte * 7200)()
            flushed = lame.lame_encode_flush(gfp, flush_buf, 7200)
            if flushed < 0:
                raise RuntimeError(f"lame_encode_flush failed (rc={flushed})")
            return bytes(mp3_buf[:written]) + bytes(flush_buf[:flushed])
        finally:
            lame.lame_close(gfp)

    def encode_question(question, round_number):
        del round_number
        rate = 16000
        lines = format_part2_lines(question)
        chunks = [b"\x00\x00" * (rate // 10)]
        for i, line in enumerate(lines):
            voice = voice_prompt if i == 0 else voice_option
            pcm, sample_rate = synth_pcm(line, voice)
            if sample_rate != rate or len(pcm) < rate * 2 * 0.3:
                raise ValueError(f"Invalid generated speech for {line!r} (rate={sample_rate}, bytes={len(pcm)})")
            pause = 0.8 if i == 0 else 0.45
            chunks.append(pcm)
            chunks.append(b"\x00\x00" * int(rate * pause))
        return encode_mp3(b"".join(chunks), rate)

    return encode_question


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("round_json", type=Path)
    parser.add_argument("--cache-dir", type=Path, default=Path(".toeic-audio"))
    parser.add_argument("--output-dir", type=Path, default=Path("audio"))
    parser.add_argument("--engine", choices=("auto", "kokoro", "flite"), default="auto")
    args = parser.parse_args()

    quiz = json.loads(args.round_json.read_text(encoding="utf-8"))
    round_number = quiz["round"]
    listening = [(i, q) for i, q in enumerate(quiz["questions"], 1) if q["part"] == "P2"]
    if len(listening) != 2 or any(len(q["options"]) != 3 for _, q in listening):
        raise ValueError("Expected two Part 2 questions with three options apiece")

    if args.engine == "kokoro":
        if not can_use_kokoro(args.cache_dir):
            raise RuntimeError("Kokoro engine requested but dependencies or model files are missing")
        engine = "kokoro"
    elif args.engine == "flite":
        engine = "flite"
    else:
        engine = "kokoro" if can_use_kokoro(args.cache_dir) else "flite"

    encode_question = make_kokoro_encoder(args.cache_dir) if engine == "kokoro" else make_flite_encoder()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for i, question in listening:
        target = args.output_dir / f"r{round_number}-q{i}.mp3"
        data = encode_question(question, round_number)
        temporary = target.with_suffix(".mp3.part")
        temporary.write_bytes(data)
        temporary.replace(target)
        print(f"{target} ({engine})")


if __name__ == "__main__":
    main()
