"""python3 -m pipeline.collect [--verify | --rebuild | --refresh]"""
import argparse
import json
import sys
from time import monotonic
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .parser import catalog, download
from .transform import project

DATA = Path(__file__).resolve().parents[1] / "data"
WORKERS = 6


def read_rows(path, *, journal=False):
    """В журнале возможен обрыв последней строки при Ctrl+C."""
    rows = {}
    if not path.exists():
        return rows
    with path.open("rb+" if journal else "rb") as file:
        while line := file.readline():
            if journal and not line.endswith(b"\n"):
                file.truncate(file.tell() - len(line))
                break
            row = json.loads(line)
            if "similarWines" in row or "fetched_at" in row:
                raise ValueError("Кэш старой версии. Для обновления используйте --refresh.")
            slug = row["source"]["slug"]
            if slug in rows and not journal:
                raise ValueError(f"Повторный slug: {slug}")
            rows[slug] = row
    return rows


def line_for(row):
    return json.dumps(row, ensure_ascii=False) + "\n"


def write(path, chunks):
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as file:
        file.writelines(chunks)
    temp.replace(path)


def sync(directory, refresh=False):
    print("Проверяю каталог и кэш…", flush=True)
    sites = catalog()
    directory.mkdir(parents=True, exist_ok=True)
    raw = directory / "raw_wines.jsonl"
    journal = directory / "download.part"
    saved = {} if refresh else read_rows(raw)
    if refresh:
        journal.unlink(missing_ok=True)
    saved.update(read_rows(journal, journal=True))
    pending = [s for s in sites if saved.get(s["slug"], {}).get("source") != s]
    print(f"Всего {len(sites)}, загрузить {len(pending)}", flush=True)
    started = monotonic()
    errors = 0
    pool = ThreadPoolExecutor(WORKERS)
    try:
        jobs = {pool.submit(download, s): s for s in pending}
        with journal.open("a", encoding="utf-8") as log:
            for n, job in enumerate(as_completed(jobs), 1):
                try:
                    row = job.result()
                    project(row)
                except Exception as exc:
                    errors += 1
                    print(jobs[job]["url"], exc, file=sys.stderr)
                    continue
                log.write(line_for(row))
                log.flush()
                saved[row["source"]["slug"]] = row
                if n == 1 or n % 20 == 0 or n == len(pending):
                    rate = (n - errors) / max(monotonic() - started, 0.001)
                    print(f"{n}/{len(pending)} · {rate:.1f} карточек/с · ошибок {errors}", flush=True)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    if errors:
        raise RuntimeError(f"Ошибок: {errors}. Повторите запуск без --refresh.")
    rows = [saved[s["slug"]] for s in sites]
    write(raw, (line_for(r) for r in rows))
    journal.unlink(missing_ok=True)


def build(directory, verify=False):
    rows = read_rows(directory / "raw_wines.jsonl")
    if not rows:
        raise ValueError("Нет исходных записей. Запустите сбор без параметров.")
    wines = [project(r) for r in rows.values()]
    path = directory / "wines.json"
    if verify:
        if wines != json.loads(path.read_text(encoding="utf-8")):
            raise ValueError("Данные различаются. Проверьте файлы перед --rebuild.")
    else:
        write(path, [json.dumps(wines, ensure_ascii=False, indent=2) + "\n"])
    print(f"Уникальных записей: {len(wines)}")


def main():
    cli = argparse.ArgumentParser(description="Сбор и проверка вин")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true", help="сверить оба файла без сети")
    mode.add_argument("--rebuild", action="store_true", help="собрать JSON без сети")
    mode.add_argument("--refresh", action="store_true", help="скачать все карточки заново")
    args = cli.parse_args()
    if not (args.verify or args.rebuild):
        # Подключаем системные сертификаты до первого импорта requests.
        import truststore
        truststore.inject_into_ssl()
        sync(DATA, args.refresh)
    build(DATA, args.verify)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("Остановлено. Для продолжения запустите без --refresh.")
    except ImportError as exc:
        sys.exit(f"{exc}. Выполните python3 -m pip install -r requirements.txt")
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        sys.exit(str(exc))
