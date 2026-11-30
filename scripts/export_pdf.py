import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright
from pypdf import PdfReader, PdfWriter


INJECT_JS = """
async () => {
  // 1. 偵測樂譜所在的 iframe（相容舊版 sheetplayer 與新版內嵌框架）
  let iframe = document.querySelector('iframe[src*="sheetplayer"]');
  if (!iframe) {
    for (const f of document.querySelectorAll('iframe')) {
      try {
        if (f.contentDocument && f.contentDocument.querySelector('svg, [class*="stave"], [class*="score"], [class*="sheet"]')) {
          iframe = f;
          break;
        }
      } catch (e) {}
    }
  }

  const doc = iframe ? iframe.contentDocument : document;
  const win = iframe ? iframe.contentWindow : window;
  if (!doc || !win) throw new Error('找不到樂譜框架');

  // 捲動到底部確保所有頁面元素完成渲染
  win.scrollTo(0, doc.body.scrollHeight);
  await new Promise(r => setTimeout(r, 800));
  win.scrollTo(0, 0);

  // 2. 搜集所有樂譜字型 URL（含網路資源與 @font-face 規則）
  const fontUrlSet = new Set();
  const collectResources = (w) => {
    try {
      w.performance.getEntriesByType('resource').forEach((r) => {
        if (r.initiatorType === 'font' || /\\.(woff2?|ttf|otf)(\\?|#|$)/i.test(r.name)) {
          fontUrlSet.add(r.name);
        }
      });
    } catch (e) {}
  };
  collectResources(win);
  collectResources(window);

  const extractFontUrlsFromCss = (cssText, baseUrl) => {
    const blockRegex = /@font-face\\s*\\{[\\s\\S]*?\\}/gi;
    const urlRegex = /url\\(\\s*(['"]?)([^'")]+)\\1\\s*\\)/gi;
    let block;
    while ((block = blockRegex.exec(cssText)) !== null) {
      let u;
      while ((u = urlRegex.exec(block[0])) !== null) {
        try {
          fontUrlSet.add(new URL(u[2], baseUrl).href);
        } catch (e) {
          fontUrlSet.add(u[2]);
        }
      }
    }
  };

  for (const targetDoc of [doc, document]) {
    targetDoc.querySelectorAll('style').forEach((s) =>
      extractFontUrlsFromCss(s.textContent, targetDoc.location.href)
    );
    for (const sheet of Array.from(targetDoc.styleSheets)) {
      try {
        Array.from(sheet.cssRules).forEach((rule) => {
          if (rule.type === CSSRule.FONT_FACE_RULE) {
            extractFontUrlsFromCss(rule.cssText, sheet.href || targetDoc.location.href);
          }
        });
      } catch (e) {
        if (sheet.href) {
          try {
            const cssText = await (await fetch(sheet.href)).text();
            extractFontUrlsFromCss(cssText, sheet.href);
          } catch (err) {}
        }
      }
    }
  }

  // 3. 以新字型名稱重新掛載，繞過 @media print 字型替換
  const loadedFamilies = [];
  let idx = 0;
  for (const url of fontUrlSet) {
    try {
      const fam = `__MusicFontFix_${idx++}__`;
      const face = new FontFace(fam, `url("${url}")`);
      await face.load();
      doc.fonts.add(face);
      loadedFamilies.push(fam);
    } catch (e) {}
  }

  // 4. 標記樂譜字型元素並移除浮水印與巨型 g 字元
  const stdFontRegex = /^(arial|helvetica|pingfang|microsoft|simsun|simhei|heiti|songti|times|sans-serif|serif|monospace|system-ui|-apple-system)/i;
  const isMusicFont = (fontFamilyStr) => {
    if (!fontFamilyStr) return false;
    const firstFont = fontFamilyStr.split(',')[0].replace(/['"]/g, '').trim();
    return Boolean(firstFont) && !stdFontRegex.test(firstFont);
  };

  const walk = (root) => {
    root.querySelectorAll('*').forEach((el) => {
      if (el.shadowRoot) walk(el.shadowRoot);

      const cs = win.getComputedStyle(el);
      const csBefore = win.getComputedStyle(el, '::before');
      const csAfter = win.getComputedStyle(el, '::after');

      if (isMusicFont(cs.fontFamily) || isMusicFont(csBefore.fontFamily) || isMusicFont(csAfter.fontFamily)) {
        el.setAttribute('data-music-font', '1');
        el.style.setProperty('--orig-music-font', cs.fontFamily);
      }

      const cls = (el.className || '').toString().toLowerCase();
      const fontSize = parseFloat(cs.fontSize);
      const text = (el.textContent || '').trim();
      if (
        cls.includes('watermark') ||
        cls.includes('qr') ||
        (fontSize > 45 && el.children.length === 0) ||
        (text === '虫虫钢琴' && el.children.length === 0)
      ) {
        el.style.setProperty('display', 'none', 'important');
      }
    });
  };
  walk(doc);

  // 5. 注入展開與去背景浮水印樣式
  const fontChain = loadedFamilies.length
    ? `${loadedFamilies.map((f) => `"${f}"`).join(', ')}, var(--orig-music-font)`
    : `var(--orig-music-font)`;

  const style = doc.createElement('style');
  style.textContent = `
    * { background-image: none !important; }
    [data-music-font="1"], [data-music-font="1"]::before, [data-music-font="1"]::after {
      font-family: ${fontChain} !important;
    }
    html, body {
      height: auto !important;
      min-height: 0 !important;
      margin: 0 !important;
      padding: 0 !important;
      overflow: visible !important;
    }
    #app, [class*="player"], [class*="sheet"], [class*="score"], [class*="box"], [class*="wrap"], [class*="content"] {
      height: auto !important;
      max-height: none !important;
      overflow: visible !important;
    }
    [class*="mask"], [class*="shadow"], [class*="cover"], [class*="tip"], [class*="btn-all"], [class*="login"],
    [class*="watermark"], [class*="qr"], img[src*="watermark"], img[src*="qr"], svg image,
    [class*="control"], [class*="audio"], [class*="tool"] {
      display: none !important;
    }
    svg, [class*="line"], [class*="row"], [class*="stave"] {
      break-inside: avoid !important;
      page-break-inside: avoid !important;
    }
  `;
  doc.head.appendChild(style);

  await new Promise(r => setTimeout(r, 400));

  // 6. 隔離樂譜框架（隱藏外層網站選單與側邊欄，確保 page.pdf() 只輸出純樂譜）
  if (iframe) {
    const fullHeight = doc.body.scrollHeight + 20;
    const keepSet = new Set();
    let curr = iframe;
    while (curr) {
      keepSet.add(curr);
      curr = curr.parentElement;
    }

    document.querySelectorAll('*').forEach((el) => {
      if (!keepSet.has(el) && !iframe.contains(el)) {
        el.style.setProperty('display', 'none', 'important');
      }
    });

    keepSet.forEach((el) => {
      if (el !== iframe && el !== document.documentElement) {
        el.style.setProperty('display', 'block', 'important');
        el.style.setProperty('position', 'static', 'important');
        el.style.setProperty('width', '100%', 'important');
        el.style.setProperty('height', 'auto', 'important');
        el.style.setProperty('max-height', 'none', 'important');
        el.style.setProperty('margin', '0', 'important');
        el.style.setProperty('padding', '0', 'important');
        el.style.setProperty('overflow', 'visible', 'important');
      }
    });

    iframe.style.setProperty('display', 'block', 'important');
    iframe.style.setProperty('position', 'relative', 'important');
    iframe.style.setProperty('width', '100%', 'important');
    iframe.style.setProperty('height', `${fullHeight}px`, 'important');
    iframe.style.setProperty('max-height', 'none', 'important');
    iframe.style.setProperty('border', 'none', 'important');
    iframe.style.setProperty('margin', '0', 'important');
    iframe.style.setProperty('padding', '0', 'important');
  }

  return {
    fontsLoaded: loadedFamilies.length,
    hasIframe: Boolean(iframe)
  };
}
"""


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|\r\n]+', "_", name).strip(" ._")
    return cleaned[:80] or "gangqinpu_score"


def trim_trailing_blank_page(raw_pdf: Path, final_pdf: Path) -> int:
    reader = PdfReader(str(raw_pdf))
    total = len(reader.pages)
    keep_count = total

    if total > 1:
        last_page = reader.pages[-1]
        text = (last_page.extract_text() or "").strip()
        contents = last_page.get_contents()
        stream_size = len(contents.get_data()) if contents else 0
        # 若最後一頁無任何文字且向量指令極少，判定為容器溢位產生的空白頁並切除
        if not text and stream_size < 800:
            keep_count = total - 1

    writer = PdfWriter()
    for i in range(keep_count):
        writer.add_page(reader.pages[i])

    with open(final_pdf, "wb") as f:
        writer.write(f)

    return keep_count


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--job-id", required=True)
    args = parser.parse_args()

    # 若貼入手機版網址，自動轉為電腦版網址
    parsed = urlparse(args.url.strip())
    target_url = args.url.strip().replace("://m.gangqinpu.com/", "://www.gangqinpu.com/")
    if not parsed.scheme:
        target_url = "https://" + target_url

    out_dir = Path("output") / args.job_id
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_pdf_path = out_dir / "_raw.pdf"

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-web-security",
                "--font-render-hinting=none",
            ],
        )
        context = browser.new_context(
            viewport={"width": 1280, "height": 900},
            device_scale_factor=2,
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        page = context.new_page()
        page.goto(target_url, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2500)

        # 擷取曲名作為 PDF 檔名
        raw_title = page.evaluate(
            """() => {
              const h1 = document.querySelector('h1');
              const t = h1 ? h1.textContent : document.title;
              return (t || '').split(/[-_|—]/)[0].trim();
            }"""
        )
        safe_title = sanitize_filename(raw_title)
        final_pdf_path = out_dir / f"{safe_title}.pdf"

        info = page.evaluate(INJECT_JS)
        print(f"Injected successfully: {info}, title: {safe_title}")
        page.wait_for_timeout(600)

        page.pdf(
            path=str(raw_pdf_path),
            format="A4",
            print_background=True,
            margin={"top": "0mm", "right": "0mm", "bottom": "0mm", "left": "0mm"},
        )
        browser.close()

    final_pages = trim_trailing_blank_page(raw_pdf_path, final_pdf_path)
    raw_pdf_path.unlink(missing_ok=True)

    meta = {
        "job_id": args.job_id,
        "title": raw_title or safe_title,
        "filename": f"{safe_title}.pdf",
        "pages": final_pages,
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved {final_pdf_path} ({final_pages} pages)")


if __name__ == "__main__":
    main()
