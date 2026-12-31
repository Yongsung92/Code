"""
유튜브 링크 하나를 인물별로 쌓아둔다: 오디오를 받아 Whisper로 영어 스크립트를 뽑아서
youtube/persons/<인물>/ 밑에 저장한다.

한국어 번역은 이 스크립트가 아니라 Claude Code 대화창에서 직접 한다 - 별도 API 키나
과금 없이 지금 이 세션이 곧 번역기이기 때문이다. en/<video_id>.txt를 채팅에 붙여넣거나
"이 스크립트 번역해줘"라고 하면, 그 결과를 ko/<video_id>.txt에 저장해주면 된다
(완전 무인 배치로 돌리고 싶을 때만 API 기반 번역이 필요한데, 지금은 그런 용도가 아니다).

폴더 구조:
  youtube/persons/<인물>/
    index.csv              - 그 인물의 영상 목록(제목/업로드일/상태/파일경로)
    en/<video_id>.txt      - 영어 스크립트(Whisper 결과, 로컬 전용 - 서버에 안 올림)
    ko/<video_id>.txt      - 한국어 번역(채팅에서 만들어서 여기에 저장, 로컬 전용)
    summary/<video_id>.txt - 영상 내용에 맞게 주제 개수를 자유롭게 잡아 주제별 5줄 이내로 요약.
                              "주제 N:" 같은 라벨 없이 "1. ...", "2. ..." 식 번호만 붙인다
                              (채팅에서 만듦, 원문 번역이 아니라 직접 재구성한 것이라 공개 대시보드에 올라감)
                              순서: 전문을 먼저 노션 표에 올리고, 그 전문으로 요약을 쓴 뒤, 마지막 줄에
                              "노션 전문: https://app.notion.com/p/<페이지 ID>"를 넣는다(화면에서 링크로 보임)

준비물:
  1. ffmpeg (Whisper/yt-dlp가 오디오 디코딩에 필요) - 없으면 winget으로 설치:
       winget install --id Gyan.FFmpeg -e
  2. pip install -r requirements.txt (yt-dlp, openai-whisper)

사용법:
  python person_transcripts.py --person "홍길동" --url "https://www.youtube.com/watch?v=XXXXXXXXXXX"

같은 영상을 다시 실행하면 이미 만들어진 영어 스크립트는 재사용한다(중간에 실패해도
이어서 할 수 있음). 처음부터 다시 하려면 --force.

Whisper 모델은 처음 실행할 때 자동으로 다운로드된다(작을수록 빠르고 부정확, 클수록 느리고
정확). GPU가 없으면 긴 영상은 시간이 꽤 걸릴 수 있다 - 기본값은 속도와 정확도를 적당히
타협한 "base"이며, --whisper-model small/medium 으로 품질을 높일 수 있다.
"""
import argparse
import csv
import datetime
import glob
import os
import re
import sys
import tempfile

# 윈도우 콘솔 기본 코드페이지(cp949)로는 영상 제목에 흔한 em dash(—) 같은 문자를
# 출력하다 UnicodeEncodeError로 죽는다. 다운로드가 다 끝난 뒤 print 한 줄 때문에
# 전체를 재시도하게 되는 걸 막기 위해 표준출력/에러를 UTF-8로 강제한다.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PERSONS_DIR = os.path.join(BASE_DIR, "persons")
COMPANIES_DIR = os.path.join(BASE_DIR, "companies")
CATEGORY_DIRS = {"person": PERSONS_DIR, "company": COMPANIES_DIR}

INDEX_FIELDS = ["video_id", "url", "title", "upload_date", "added_at", "status", "en_path", "ko_path", "summary_path", "error"]

DEFAULT_WHISPER_MODEL = "base"


def ensure_ffmpeg_on_path() -> None:
    """winget으로 방금 설치한 ffmpeg는 이 프로세스의 PATH에는 아직 안 잡힐 수 있으므로
    (PATH 갱신은 새 셸부터 적용), winget 설치 폴더를 직접 찾아 PATH 맨 앞에 끼워 넣는다."""
    import shutil
    if shutil.which("ffmpeg"):
        return
    pattern = os.path.expandvars(
        r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg_*\ffmpeg-*\bin"
    )
    for bin_dir in glob.glob(pattern):
        if os.path.exists(os.path.join(bin_dir, "ffmpeg.exe")):
            os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")
            return


def sanitize_person(name: str) -> str:
    name = name.strip()
    name = re.sub(r'[\\/:*?"<>|]', "_", name)
    if not name:
        raise ValueError("인물 이름이 비어 있습니다.")
    return name


_VIDEO_ID_PATTERNS = [
    r"(?:v=|/)([0-9A-Za-z_-]{11})(?:[&?/]|$)",
]


def extract_video_id(url: str) -> str:
    for pattern in _VIDEO_ID_PATTERNS:
        m = re.search(pattern, url)
        if m:
            return m.group(1)
    raise ValueError(f"URL에서 video_id를 찾을 수 없습니다: {url}")


def entity_dir(name: str, category: str) -> str:
    safe_name = sanitize_person(name)
    d = os.path.join(CATEGORY_DIRS[category], safe_name)
    os.makedirs(os.path.join(d, "en"), exist_ok=True)
    os.makedirs(os.path.join(d, "ko"), exist_ok=True)
    _register_entity(safe_name, category)
    return d


def _register_entity(safe_name: str, category: str) -> None:
    """대시보드가 '어떤 인물/기업 폴더들이 있는지' 알 수 있도록 manifest.csv에 이름을 적어둔다
    (정적 페이지는 서버 쪽 디렉터리 목록을 볼 수 없어서, 목록을 파일로 남겨야 한다)."""
    manifest_path = os.path.join(CATEGORY_DIRS[category], "manifest.csv")
    names = []
    if os.path.exists(manifest_path):
        with open(manifest_path, encoding="utf-8-sig") as f:
            lines = [line.strip() for line in f if line.strip()]
        # 첫 줄은 헤더(category 이름 자체)이므로 데이터로 취급하지 않는다.
        names = lines[1:] if lines and lines[0] == category else lines
    if safe_name not in names:
        names.append(safe_name)
        names.sort()
        with open(manifest_path, "w", encoding="utf-8-sig") as f:
            f.write(category + "\n")
            f.write("\n".join(names) + "\n")


def load_index(pdir: str) -> dict:
    path = os.path.join(pdir, "index.csv")
    rows = {}
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                rows[r["video_id"]] = r
    return rows


def save_index(pdir: str, rows: dict) -> None:
    path = os.path.join(pdir, "index.csv")
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=INDEX_FIELDS)
        writer.writeheader()
        for video_id in sorted(rows, key=lambda k: rows[k].get("added_at", "")):
            writer.writerow(rows[video_id])


def download_audio(url: str, out_dir: str) -> tuple:
    import yt_dlp

    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": os.path.join(out_dir, "%(id)s.%(ext)s"),
        # URL에 플레이리스트(&list=...)가 같이 붙어 있어도 그 영상 하나만 받는다 -
        # 꺼두면 info["id"]가 플레이리스트 id가 되어 버려 엉뚱한 파일을 찾다가 실패한다.
        "noplaylist": True,
        # 웹 플레이어 경로가 "The page needs to be reloaded", android는 "format not available"
        # 오류를 내는 경우가 있어(유튜브 쪽 변경으로 종종 깨짐) android_vr 클라이언트로 우회한다.
        "extractor_args": {"youtube": {"player_client": ["android_vr"]}},
        "postprocessors": [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "128",
        }],
        "quiet": True,
        "no_warnings": True,
        # 긴 영상은 단일 스트림 다운로드가 중간에 끊기는 경우가 있어(예: "N bytes read, M more
        # expected"), 레인지 요청으로 잘게 쪼개 받고 끊기면 그 청크만 재시도하게 한다.
        "http_chunk_size": 2 * 1024 * 1024,
        "retries": 20,
        "retry_sleep_functions": {"http": lambda n: min(2 * (n + 1), 15)},
        "socket_timeout": 30,
        "fragment_retries": 10,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        video_id = info["id"]
        title = info.get("title", video_id)
        upload_date = info.get("upload_date", "")  # YYYYMMDD
        audio_path = os.path.join(out_dir, f"{video_id}.mp3")
        if not os.path.exists(audio_path):
            raise RuntimeError(f"오디오 파일을 찾을 수 없습니다: {audio_path}")
        return audio_path, title, video_id, upload_date


_whisper_model_cache = {}


def transcribe(audio_path: str, model_name: str, language: str) -> str:
    import whisper

    if model_name not in _whisper_model_cache:
        print(f"  Whisper 모델({model_name}) 로딩 중... (처음이면 다운로드 시간이 걸립니다)")
        _whisper_model_cache[model_name] = whisper.load_model(model_name)
    model = _whisper_model_cache[model_name]

    kwargs = {} if language == "auto" else {"language": language}
    result = model.transcribe(audio_path, **kwargs)
    return result["text"].strip()


def process_video(entity: str, url: str, whisper_model: str, language: str, force: bool, category: str = "person") -> None:
    pdir = entity_dir(entity, category)
    rows = load_index(pdir)

    try:
        video_id = extract_video_id(url)
    except ValueError:
        video_id = None

    if video_id and video_id in rows and rows[video_id]["status"] == "완료" and not force:
        print(f"[{video_id}] 이미 처리된 영상입니다 (건너뜀, 다시 하려면 --force).")
        return

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    title = rows.get(video_id, {}).get("title") or url
    upload_date = rows.get(video_id, {}).get("upload_date", "")
    en_path = None

    try:
        en_path = os.path.join(pdir, "en", f"{video_id}.txt") if video_id else None

        english_text = None
        if en_path and os.path.exists(en_path) and not force:
            print(f"[{video_id}] 영어 스크립트 이미 있음, 재사용")
            with open(en_path, encoding="utf-8") as f:
                english_text = f.read()

        if english_text is None:
            print(f"오디오 다운로드 중: {url}")
            ensure_ffmpeg_on_path()
            with tempfile.TemporaryDirectory() as tmp_dir:
                audio_path, title, video_id, upload_date = download_audio(url, tmp_dir)
                en_path = os.path.join(pdir, "en", f"{video_id}.txt")
                print(f"[{video_id}] {title}")
                print("  음성인식 중 (Whisper)...")
                english_text = transcribe(audio_path, whisper_model, language)
            with open(en_path, "w", encoding="utf-8") as f:
                f.write(english_text)

        ko_path = os.path.join(pdir, "ko", f"{video_id}.txt")
        ko_rel = os.path.relpath(ko_path, pdir) if os.path.exists(ko_path) else rows.get(video_id, {}).get("ko_path", "")
        summary_path = os.path.join(pdir, "summary", f"{video_id}.txt")
        summary_rel = os.path.relpath(summary_path, pdir) if os.path.exists(summary_path) else rows.get(video_id, {}).get("summary_path", "")

        rows[video_id] = {
            "video_id": video_id,
            "url": url,
            "title": title,
            "upload_date": upload_date,
            "added_at": rows.get(video_id, {}).get("added_at", now),
            "status": "완료",
            "en_path": os.path.relpath(en_path, pdir),
            "ko_path": ko_rel,
            "summary_path": summary_rel,
            "error": "",
        }
        save_index(pdir, rows)
        print(f"[{video_id}] 영어 스크립트 완료: {en_path}")
        if not ko_rel:
            print("  한국어 번역은 아직 없습니다 - 채팅에서 번역을 요청하면 ko/ 폴더에 저장해드립니다.")
        if not summary_rel:
            print("  요약도 아직 없습니다 - 전문을 노션에 올린 뒤 채팅에서 요약을 요청하면 노션 링크와 함께 summary/ 폴더에 저장해드립니다(주제 개수는 내용에 맞게, 주제당 5줄 이내).")

    except Exception as e:
        key = video_id or url
        en_saved = os.path.relpath(en_path, pdir) if en_path and os.path.exists(en_path) else rows.get(key, {}).get("en_path", "")
        rows[key] = {
            "video_id": key,
            "url": url,
            "title": title,
            "upload_date": upload_date,
            "added_at": rows.get(key, {}).get("added_at", now),
            "status": "실패",
            "en_path": en_saved,
            "ko_path": rows.get(key, {}).get("ko_path", ""),
            "summary_path": rows.get(key, {}).get("summary_path", ""),
            "error": str(e),
        }
        save_index(pdir, rows)
        print(f"[실패] {e}", file=sys.stderr)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--person", help="인물 이름 (예: 홍길동) - youtube/persons/ 밑에 쌓인다")
    parser.add_argument("--company", help="기업 이름 (예: Marvell) - youtube/companies/ 밑에 쌓인다")
    parser.add_argument("--url", required=True, help="유튜브 영상 URL")
    parser.add_argument("--whisper-model", default=DEFAULT_WHISPER_MODEL,
                         help="tiny/base/small/medium/large (기본: base)")
    parser.add_argument("--language", default="en", help="원본 오디오 언어 코드, auto면 자동감지 (기본: en)")
    parser.add_argument("--force", action="store_true", help="이미 처리된 단계도 다시 수행")
    args = parser.parse_args()

    if bool(args.person) == bool(args.company):
        parser.error("--person 또는 --company 중 정확히 하나를 지정하세요.")
    category = "company" if args.company else "person"
    entity = args.company or args.person

    process_video(entity, args.url, args.whisper_model, args.language, args.force, category)


if __name__ == "__main__":
    main()
