"""Google Drive share links for the bot: file links and folder links (a folder shared with "Anyone with the link").

A folder is listed through Drive's embedded folder view, which needs no API key:
https://drive.google.com/embeddedfolderview?id=<folder id> lists each file as a link to /file/d/<file id> with its title.
"""
import html
import re

FILE_LINK = re.compile(r"https://drive\.google\.com/(?:file/d/([\w-]{20,})(?:/[^?#]*)?|(?:open|uc)\?(?:[^#]*&)?id=([\w-]{20,}))(?:[?&#].*)?")
FOLDER_LINK = re.compile(r"https://drive\.google\.com/drive/(?:u/\d+/)?folders/([\w-]{20,})/?(?:[?#].*)?")
MAX_ZIPS = 4


def file_download(url_or_id):
    """Direct download link for a Drive file share link (or a bare file id), else None."""
    if re.fullmatch(r"[\w-]{20,}", url_or_id):
        fid = url_or_id
    else:
        m = FILE_LINK.fullmatch(url_or_id)
        if not m:
            return None
        fid = m.group(1) or m.group(2)
    return f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"


def folder_id(url):
    m = FOLDER_LINK.fullmatch(url)
    return m.group(1) if m else None


def folder_view(fid):
    return f"https://drive.google.com/embeddedfolderview?id={fid}"


def folder_files(page):
    """[(title, file id)] of the files an embedded folder view lists (sub-folders left out)."""
    out = []
    for m in re.finditer(r'<a href="https://drive\.google\.com/file/d/([\w-]{20,})/[^"]*"[^>]*>.*?<div class="flip-entry-title">([^<]*)</div>', page, re.S):
        out.append((html.unescape(m.group(2)).strip(), m.group(1)))
    return out


def folder_zips(page):
    """The .zip files of a folder view, [(title, download url)]; ValueError when there are none or too many to check."""
    zips = [(t, file_download(i)) for t, i in folder_files(page) if t.lower().endswith(".zip")]
    if not zips:
        raise ValueError("the Drive folder has no .zip file (share the folder with \"Anyone with the link\", or send the zip's own link)")
    if len(zips) > MAX_ZIPS:
        raise ValueError(f"the Drive folder has {len(zips)} zip files; send the link of the one to check (at most {MAX_ZIPS} per check)")
    return zips
