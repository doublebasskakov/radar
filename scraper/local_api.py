"""Бесплатный HTTP API тематического разбора для одного запуска сборщика.

Веса с Hugging Face фиксированы по версии и SHA-256. Тексты обрабатываются
через ONNX Runtime на CPU самого runner. Слушаем только loopback до конца пакета.
"""
from collections import Counter
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import threading
import time

import requests

MODEL = "Xenova/multilingual-e5-small"
REV = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
FILES = {"tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
         "onnx/model_quantized.onnx": "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193"}
# Близость к тематическим примерам служит для отбора и сортировки.
# Из неё нельзя получить достоверные дату, адрес или название события.
PROTOTYPES = {
    "music": ("Концерт новой академической музыки, современных композиторов, ансамбля и электроники, электроакустика", "Contemporary composition, new music ensemble concert, live electronics and electroacoustic music"),
    "soundart": ("Саунд-арт, звуковая инсталляция, шум, полевые записи, свободная импровизация", "Experimental sound art, sound installation, field recordings, free improvisation"),
    "club": ("Экспериментальная клубная электроника и аудиовизуальный лайв в клубе", "Experimental electronic club night, audiovisual live set"),
    "theatre": ("Показ экспериментального спектакля, документальный театр, новая драма, современная хореография", "Experimental theatre performance, new drama, contemporary dance show"),
    "performance": ("Художественный перформанс, акция, телесное искусство в галерее", "Performance art and body art in a gallery"),
    "media": ("Выставка видеоарта, медиаискусства, света, мультимедийных и интерактивных инсталляций", "Media art show, video art, immersive digital light installation"),
    "gallery": ("Открытие выставки современного концептуального искусства, работы художников, галерея", "Contemporary art exhibition, conceptual art and installations at an art museum"),
    "cinema": ("Показ экспериментального кино и авторских фильмов, встреча с режиссером", "Screening of experimental film and artist cinema"),
    "biennial": ("Биеннале современного искусства, международная программа художников", "Contemporary art biennial"),
    "fair": ("Ярмарка современного искусства с участием независимых галерей", "Contemporary art fair with galleries"),
    "lecture": ("Лекция, дискуссия с художниками и кураторами о современном искусстве", "Public talk on contemporary art with artists and curators"),
    "other": ("Йога, медитация, отдых, спорт, терапия и здоровье", "Wellness retreat, yoga, meditation and health",
              "Продаются новогодние подарки, скидки на покупки, праздничные поздравления и режим работы", "Sale, discounts, holiday greetings, shopping, opening hours",
              "Новости, воспоминания и фотоотчет о прошедшем событии, итоги года", "News, a review of a past event, year in review",
              "Набор на обучение, прием заявок, открытый конкурс, вакансия", "Call for applications, training course, open position"),
}


def weights(name):
    path = Path(".radar-e5") / name
    path.parent.mkdir(parents=True, exist_ok=True)
    def verified():
        if not path.is_file():
            return False
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == FILES[name]
    if verified():
        return path
    for attempt in range(3):
        try:
            with requests.get(f"https://huggingface.co/{MODEL}/resolve/{REV}/{name}",
                              stream=True, timeout=(10, 55)) as response:
                response.raise_for_status()
                with path.open("wb") as out:
                    for block in response.iter_content(1024 * 512):
                        out.write(block)
            if verified():
                return path
        except requests.RequestException:
            pass
        time.sleep(2 + attempt)
    raise RuntimeError(f"Не удалось проверить файл модели {name}")


class Classifier:
    def __init__(self):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self.tokenizer = Tokenizer.from_file(str(weights("tokenizer.json")))
        self.tokenizer.enable_truncation(max_length=224, stride=24)
        self.tokenizer.no_padding()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 3
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(weights("onnx/model_quantized.onnx")), opts,
                                            providers=["CPUExecutionProvider"])
        self.labels = [key for key, group in PROTOTYPES.items() for _ in group]
        self.vectors = self.encode([text for group in PROTOTYPES.values() for text in group])

    def encode(self, texts):
        import numpy as np
        # Учитываем также конец длинного поста, где часто указаны площадка и время.
        rows = []
        for i, doc in enumerate(self.tokenizer.encode_batch(["query: " + text for text in texts])):
            rows.extend((i, part.ids) for part in [doc, *doc.overflowing])
        rows.sort(key=lambda pair: len(pair[1]))
        vectors = None
        inputs = {i.name for i in self.session.get_inputs()}
        for offset in range(0, len(rows), 12):
            batch = rows[offset:offset+12]
            ids = np.full((len(batch), len(batch[-1][1])), 1, dtype=np.int64)
            mask = np.zeros_like(ids)
            for i, (_, tokens) in enumerate(batch):
                ids[i, :len(tokens)] = tokens
                mask[i, :len(tokens)] = 1
            fields = dict(input_ids=ids, attention_mask=mask, token_type_ids=np.zeros_like(ids))
            output = self.session.run(None, {k: fields[k] for k in inputs})[0]
            if output.ndim == 3:
                output = (output * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1, keepdims=True)
            if vectors is None:
                vectors = np.zeros((len(texts), output.shape[-1]), dtype=np.float32)
            for (index, _), v in zip(batch, output):
                vectors[index] += v
        norm = np.linalg.norm(vectors, axis=1, keepdims=True)
        if not np.all(np.isfinite(norm) & (norm > 0)):
            raise ValueError("bad embeddings")
        return vectors / norm

    def __call__(self, texts):
        scores = self.encode(texts) @ self.vectors.T
        predictions = []
        for row in scores:
            best = {label: max(float(s) for s, name in zip(row, self.labels) if name == label)
                    for label in PROTOTYPES}
            other = best.pop("other")
            cat = max(best, key=best.get)
            predictions.append({"category": cat, "margin": round(best[cat]-other, 5)})
        return predictions


@contextmanager
def endpoint(classifier):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/v1/classify":
                return self.send_error(404)
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length < 2_000_000:
                return self.send_error(413)
            try:
                texts = json.loads(self.rfile.read(length))["texts"]
                if (not isinstance(texts, list) or not 1 <= len(texts) <= 64
                        or not all(isinstance(t, str) and 0 < len(t) <= 20000 for t in texts)):
                    raise ValueError()
            except (KeyError, ValueError, TypeError):
                return self.send_error(400)
            data = json.dumps({"model": MODEL, "items": classifier(texts)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1/classify"
        finally:
            server.shutdown()
            worker.join()


def classify(items, classifier=None):
    if not items:
        return []
    start = time.monotonic()
    result = []
    with endpoint(classifier or Classifier()) as url, requests.Session() as client:
        client.trust_env = False
        for i in range(0, len(items), 48):
            texts = [row["text"] for row in items[i:i+48]]
            response = client.post(url, json={"texts": texts}, timeout=(5, 120), allow_redirects=False)
            response.raise_for_status()
            batch = response.json()["items"]
            if len(batch) != len(texts) or not all(r.get("category") in PROTOTYPES for r in batch):
                raise ValueError("Неполный ответ локального API")
            result.extend(batch)
            if i % 240 == 0 or len(result) == len(items):
                print(f"E5 CPU — {len(result)}/{len(items)} за {time.monotonic()-start:.1f} c", flush=True)
    return result


def identity(key):
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def snapshot(rows):
    keys = [identity(it["key"]) for it in rows]
    if not keys or len(set(keys)) != len(keys):
        raise ValueError("Ожидается непустая очередь с уникальными идентификаторами")
    return hashlib.sha256("\n".join(sorted(keys)).encode()).hexdigest()


if __name__ == "__main__":
    from . import robot
    rows = json.loads(Path(".radar-queue.json").read_text())
    print("Пакет", len(rows), snapshot(rows), Counter(r["region"] for r in rows), flush=True)
    predictions = classify(rows)
    print("Темы", Counter(it["category"] for it in predictions if it["margin"] >= 0))
    print("Есть художественный метод", sum(bool(robot._ART_FOCUS.search(it["text"]) or
        robot._METHOD.search(it["text"])) for it in rows))
    print("Всего ответов API", len(predictions), flush=True)
