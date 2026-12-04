"""Generate the two Part 2 MP3s for a scheduled round JSON file."""

import argparse
import json
from pathlib import Path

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


def encode_question(kokoro, question, round_number):
    rate = 24000
    british = round_number % 3 == 0
    voices = ("bf_emma", "bm_george") if british else ("af_heart", "am_michael")
    language = "en-gb" if british else "en-us"
    labels = ("Ay", "B", "C")
    lines = [question["prompt"], *(f"{label}. {text}" for label, text in zip(labels, question["options"], strict=True))]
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("round_json", type=Path)
    parser.add_argument("--cache-dir", type=Path, default=Path(".toeic-audio"))
    parser.add_argument("--output-dir", type=Path, default=Path("audio"))
    args = parser.parse_args()

    quiz = json.loads(args.round_json.read_text(encoding="utf-8"))
    round_number = quiz["round"]
    listening = [(i, q) for i, q in enumerate(quiz["questions"], 1) if q["part"] == "P2"]
    if len(listening) != 2 or any(len(q["options"]) != 3 for _, q in listening):
        raise ValueError("Expected two Part 2 questions with three options apiece")

    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    session = KokoroSession(
        str(args.cache_dir / "kokoro.onnx"),
        sess_options=options,
        providers=["CPUExecutionProvider"],
    )
    kokoro = Kokoro.from_session(session, str(args.cache_dir / "voices.bin"))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for i, question in listening:
        target = args.output_dir / f"r{round_number}-q{i}.mp3"
        data = encode_question(kokoro, question, round_number)
        temporary = target.with_suffix(".mp3.part")
        temporary.write_bytes(data)
        temporary.replace(target)
        print(target)


if __name__ == "__main__":
    main()
