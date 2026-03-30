"""
OCR module for Windows using Tesseract and pdf2image.

Features:
- Works with single images, folders of images, or PDF documents.
- Converts PDF pages to images (requires `poppler` on Windows if input is PDF).
- Runs Tesseract via pytesseract, calculates per-page average confidence using `image_to_data`.
- Produces one JSON file per page with metadata (page number, text, avg_confidence, word_count, source filename).

Requirements (install with pip):
    pip install pytesseract pdf2image pillow


"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, asdict
from pathlib import Path
from statistics import mean
from typing import List, Optional, Tuple, Union

from PIL import Image
import pytesseract

try:
    from pdf2image import convert_from_path
except Exception:  # pragma: no cover - graceful fallback if pdf2image isn't available
    convert_from_path = None


logging.basicConfig(level=logging.INFO, format='[%(levelname)s] %(message)s')
logger = logging.getLogger(__name__)


@dataclass
class PageResult:
    """Результат OCR для отдельной страницы/изображения.

    Поля:
        page_number: int -- номер страницы (1-based)
        text: str -- распознанный текст
        avg_confidence: Optional[float] -- средняя уверенность Tesseract для страницы (0-100) или None
        word_count: int -- количество слов в тексте
        source: str -- имя исходного файла или документа
    """

    page_number: int
    text: str
    avg_confidence: Optional[float]
    word_count: int
    source: str


def configure_tesseract(tesseract_path: Optional[Union[str, Path]] = None) -> None:
    """Настройка пути к исполняемому файлу Tesseract на Windows.

    Если path не указан, предполагается что tesseract доступен в PATH.

    Args:
        tesseract_path: путь к tesseract.exe 
    """
    if tesseract_path:
        pytesseract.pytesseract.tesseract_cmd = str(tesseract_path)
        logger.info(f"Tesseract path set to: {pytesseract.pytesseract.tesseract_cmd}")
    else:
        logger.info("Using Tesseract from PATH (no explicit path provided).")


def _ocr_image_get_text_and_conf(image: Image.Image, lang: str = 'eng') -> Tuple[str, Optional[float]]:
    """Выполняет OCR на PIL Image и возвращает (text, avg_confidence).

    Использует pytesseract.image_to_data чтобы получить поэлементные confidence и считает среднее
    (игнорируя значения -1, которые означают отсутствие данных).
    """
    # Получаем полный текст
    text = pytesseract.image_to_string(image, lang=lang)

    # Получаем подробные данные для вычисления confidence
    data = pytesseract.image_to_data(image, lang=lang, output_type=pytesseract.Output.DICT)
    confs = []
    for conf in data.get('conf', []):
        try:
            c = int(conf)
        except Exception:
            # иногда conf может быть пустой строкой
            continue
        if c >= 0:
            confs.append(c)

    avg_conf = float(mean(confs)) if confs else None
    return text, avg_conf


def ocr_images_list(images: List[Path], lang: str = 'rus') -> List[PageResult]:
    """Применяет OCR ко списку файлов-изображений (в порядке списка).

    Args:
        images: список pathlib.Path для файлов изображений
        lang: код языка для Tesseract (например 'rus' или 'eng')

    Returns:
        Список PageResult в том же порядке, что и входной список.
    """
    results: List[PageResult] = []
    for idx, img_path in enumerate(images, start=1):
        logger.info(f"Processing image {idx}/{len(images)}: {img_path}")
        img = Image.open(img_path)
        text, avg_conf = _ocr_image_get_text_and_conf(img, lang=lang)
        word_count = len(text.split())
        results.append(PageResult(page_number=idx, text=text, avg_confidence=avg_conf, word_count=word_count, source=str(img_path.name)))
    return results


def ocr_pdf(pdf_path: Path, dpi: int = 300, lang: str = 'eng', poppler_path: Optional[Union[str, Path]] = None) -> List[PageResult]:
    """Конвертирует PDF в изображения (по страницам) и выполняет OCR на каждой странице.

    Требования:
        Установлен пакет pdf2image и доступен Poppler (на Windows укажите poppler_path).

    Args:
        pdf_path: путь к PDF документу
        dpi: разрешение для конвертации страниц
        lang: код языка для Tesseract
        poppler_path: путь к папке bin Poppler (Windows), если требуется

    Returns:
        Список PageResult — по одному элементу на страницу.
    """
    if convert_from_path is None:
        raise RuntimeError("pdf2image.convert_from_path is not available. Install pdf2image and poppler to process PDFs.")

    logger.info(f"Converting PDF to images: {pdf_path} (dpi={dpi})")
    convert_kwargs = {"dpi": dpi}
    if poppler_path:
        convert_kwargs['poppler_path'] = str(poppler_path)

    pil_images = convert_from_path(str(pdf_path), **convert_kwargs)
    results: List[PageResult] = []
    for i, pil_img in enumerate(pil_images, start=1):
        logger.info(f"Running OCR on PDF page {i}/{len(pil_images)}")
        text, avg_conf = _ocr_image_get_text_and_conf(pil_img, lang=lang)
        word_count = len(text.split())
        results.append(PageResult(page_number=i, text=text, avg_confidence=avg_conf, word_count=word_count, source=pdf_path.name))
    return results


def save_page_jsons(pages: List[PageResult], output_dir: Path, base_name: Optional[str] = None) -> List[Path]:
    """Сохраняет каждый PageResult в отдельный JSON-файл в output_dir.

    Имена файлов: {base_name or source_stem}_page_{page_number:03d}.json

    Args:
        pages: список PageResult
        output_dir: директория куда сохранять
        base_name: базовое имя файла (без расширения). Если None, используется имя source первого элемента.

    Returns:
        Список путей сохранённых JSON-файлов.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    saved_paths: List[Path] = []

    # Если base_name не указан, пробуем взять имя источника первой страницы без расширения
    if not base_name:
        if pages:
            base_name = Path(pages[0].source).stem
        else:
            base_name = 'ocr_document'

    for p in pages:
        fname = f"{base_name}_page_{p.page_number:03d}.json"
        out_path = output_dir / fname
        payload = asdict(p)
        # Если avg_confidence — float, можно округлить
        if payload.get('avg_confidence') is not None:
            payload['avg_confidence'] = round(payload['avg_confidence'], 2)
        with out_path.open('w', encoding='utf-8') as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        saved_paths.append(out_path)
        logger.info(f"Saved page JSON: {out_path}")
    return saved_paths


def ocr_document(
    input_path: Union[str, Path],
    output_dir: Union[str, Path],
    lang: str = 'eng',
    dpi: int = 300,
    poppler_path: Optional[Union[str, Path]] = None,
    tesseract_path: Optional[Union[str, Path]] = None,
) -> List[Path]:
    """Главная функция модуля: обрабатывает документ (PDF или изображение/папку) и сохраняет JSON-файлы по страницам.

    Поддерживаемые входы:
      - PDF файл
      - одиночный файл-изображение
      - папка с изображениями (обрабатывается в алфавитном порядке)

    Args:
        input_path: путь к входному файлу или папке
        output_dir: куда сохранять JSON'ы
        lang: язык для Tesseract
        dpi: разрешение для конвертации PDF
        poppler_path: путь к bin Poppler (только для PDF на Windows)
        tesseract_path: путь к tesseract.exe (Windows)

    Returns:
        Список сохранённых JSON-файлов (пути)
    """
    input_path = Path(input_path)
    output_dir = Path(output_dir)

    # Настраиваем tesseract если указан
    if tesseract_path:
        configure_tesseract(tesseract_path)

    if input_path.is_dir():
        # собираем изображения внутри директории
        images = sorted([p for p in input_path.iterdir() if p.suffix.lower() in ('.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp')])
        if not images:
            raise FileNotFoundError(f"No images found in directory: {input_path}")
        pages = ocr_images_list(images, lang=lang)
        base_name = input_path.name
    elif input_path.is_file() and input_path.suffix.lower() == '.pdf':
        pages = ocr_pdf(input_path, dpi=dpi, lang=lang, poppler_path=poppler_path)
        base_name = input_path.stem
    elif input_path.is_file() and input_path.suffix.lower() in ('.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp'):
        pages = ocr_images_list([input_path], lang=lang)
        base_name = input_path.stem
    else:
        raise ValueError(f"Unsupported input path: {input_path}")

    saved = save_page_jsons(pages, output_dir, base_name=base_name)
    return saved


if __name__ == '__main__':
    # Пример использования при запуске как скрипта. Пользователь может заменить пути на свои.
    import argparse

    parser = argparse.ArgumentParser(description='OCR document to per-page JSON files (Windows-friendly).')
    parser.add_argument('input', help='Input file (PDF or image) or directory with images')
    parser.add_argument('output', help='Output directory for JSON files')
    parser.add_argument('--lang', default='rus+eng', help='Tesseract language code (default: eng)')
    parser.add_argument('--dpi', type=int, default=300, help='DPI for PDF conversion (default: 300)')
    parser.add_argument('--poppler', default=None, help='Poppler bin path (Windows)')
    parser.add_argument('--tesseract', default=None, help='Tesseract executable path (Windows)')

    args = parser.parse_args()
        
    # Путь по умолчанию (ваш)
    DEFAULT_POPPLER_BIN = "C:/Users/User/Documents/my projects/poppler/Library/bin"
    DEFAULT_TESSERACT_EXE = "C:/Program Files/Tesseract-OCR/tesseract.exe"

    # Используем либо то, что передали, либо дефолт
    poppler_arg = Path(args.poppler) if args.poppler else DEFAULT_POPPLER_BIN
    tesseract_arg = Path(args.tesseract) if args.tesseract else DEFAULT_TESSERACT_EXE

    # Проверки и полезные ошибки
    if not (poppler_arg.exists() and any((poppler_arg / exe).exists() for exe in ("pdfinfo.exe", "pdftoppm.exe"))):
        raise FileNotFoundError(
            f"Poppler не найден в '{poppler_arg}'. Убедитесь, что папка существует и содержит pdfinfo.exe и pdftoppm.exe."
        )

    if not (tesseract_arg.exists() or (tesseract_arg.parent.exists() and (tesseract_arg / 'tesseract.exe').exists())):
        # допустим пользователь указал папку вместо exe — проверим обе вариации
        # но в большинстве случаев лучше указывать путь к tesseract.exe
        # просто логируем предупреждение:
        logger.warning(f"Tesseract не найден по '{tesseract_arg}'. Если распознавание не работает, укажите полный путь к tesseract.exe")

    try:
        saved = ocr_document(
            args.input,
            args.output,
            lang=args.lang,
            dpi=args.dpi,
            poppler_path=str(poppler_arg),
            tesseract_path=str(tesseract_arg),
        )
        print(f"Saved {len(saved)} JSON files to {args.output}")
    except Exception as e:
        logger.exception("Processing failed: %s", e)
