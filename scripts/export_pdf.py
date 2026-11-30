import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright
from pypdf import PdfReader, PdfWriter


INJECT_JS = """
async () => {
  // 1. 捲動頁面觸發所有延遲載入的樂譜區塊
  window.scrollTo(0, document.body.scrollHeight);
  await new Promise(r => setTimeout(r, 800));
  window.scrollTo(0, 0);

  // 2. 搜集所有樂譜字型 URL（含網路資源與 @font-face 規則）
  const fontUrlSet = new Set();
  try {
    window.performance.getEntriesByType('resource').forEach((r) => {
      if (r.initiatorType === 'font' || /\\.(woff2?|ttf|otf)(\\?|#|$)/i.test(r.name)) {
        fontUrlSet.add(r.name);
      }
    });
  } catch (e) {}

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

  document.querySelectorAll('style').forEach((s) =>
    extractFontUrlsFromCss(s.textContent, document.location.href)
  );
  for (const sheet of Array.from(document.styleSheets)) {
    try {
      Array.from(sheet.cssRules).forEach((rule) => {
        if (rule.type === CSSRule.FONT_FACE_RULE) {
          extractFontUrlsFromCss(rule.cssText, sheet.href || document.location.href);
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

  // 3. 以新字型名稱重新掛載，繞過 @media print 字型覆寫
  const loadedFamilies = [];
  let idx = 0;
  for (const url of fontUrlSet) {
    try {
      const fam = `__MusicFontFix_${idx++}__`;
      const face = new FontFace(fam, `url("${url}")`);
      await face.load();
      document.fonts.add(face);
      loadedFamilies.push(fam);
    } catch (e) {}
  }

  // 4. 標記樂譜字型元素並隱藏浮水印與巨型 g 字元
  const stdFontRegex = /^(arial|helvetica|pingfang|microsoft|simsun|simhei|heiti|songti|times|sans-serif|serif|monospace|system-ui|-apple-system)/i;
  const isMusicFont = (fontFamilyStr) => {
    if (!fontFamilyStr) return false;
    const firstFont = fontFamilyStr.split(',')[0].replace(/['"]/g, '').trim();
    return Boolean(firstFont) && !stdFontRegex.test(firstFont);
  };

  const walk = (root) => {
    root.querySelectorAll('*').forEach((el) => {
      if (el.shadowRoot) walk(el.shadowRoot);

      const cs = window.getComputedStyle(el);
      const csBefore = window.getComputedStyle(el, '::before');
      const csAfter = window.getComputedStyle(el, '::after');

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
  walk(document);

  // 5. 若為內嵌式網頁（無獨立 sheetplayer 網址），僅保留包含樂譜 SVG 的主容器
  const svgs = Array.from(document.querySelectorAll('svg')).filter(s => s.getBoundingClientRect().height > 30);
  if (svgs.length > 0 && !location.pathname.includes('sheetplayer')) {
    let container = svgs[0].parentElement;
    while (container && container !== document.body) {
      if (container.querySelectorAll('svg').length >= svgs.length) break;
      container = container.parentElement;
    }
    if (container && container !== document.body) {
      const keepSet = new Set();
      let curr = container;
      while (curr) {
        keepSet.add(curr);
        curr = curr.parentElement;
      }
      document.querySelectorAll('*').forEach((el) => {
        if (!keepSet.has(el) && !container.contains(el)) {
          el.style.setProperty('display', 'none', 'important');
        }
      });
      keepSet.forEach((el) => {
        if (el !== document.documentElement) {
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
    }
  }

  // 6. 注入字型鎖定與去浮水印樣式
  const fontChain = loadedFamilies.length
    ? `${loadedFamilies.map((f) => `"${f}"`).join(', ')}, var(--orig-music-font)`
    : `var(--orig-music-font)`;

  const style = document.createElement('style');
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
      background: #ffffff !important;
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
  document.head.appendChild(style);

  return {
    fontsLoaded: loadedFamilies.length,
    svgCount: document.querySelectorAll('svg').length,
    bodyHeight: document.body.scrollHeight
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
        page.goto(target_url, wait_until="domcontentloaded", timeout=60000)

        # 擷取曲名
        page.wait_for_selector("h1", timeout=20000)
        raw_title = page.evaluate(
            """() => {
              const h1 = document.querySelector('h1');
              const t = h1 ? h1.textContent : document.title;
              return (t || '').split(/[-_|—]/)[0].trim();
            }"""
        )
        safe_title = sanitize_filename(raw_title)
        final_pdf_path = out_dir / f"{safe_title}.pdf"

        # 檢查是否有獨立的 sheetplayer iframe，若有則直接導向內層播放器網址避免嵌套空白
        iframe_src = page.evaluate(
            """() => {
              const f = document.querySelector('iframe[src*="sheetplayer"]');
              return f ? f.src : null;
            }"""
        )
        if iframe_src:
            print(f"Navigating directly to sheetplayer: {iframe_src}")
            page.goto(iframe_src, wait_until="domcontentloaded", referer=target_url, timeout=60000)

        # 主動等待五線譜 SVG 實際渲染完成（最多等 30 秒，解決跨海載入延遲導致空白頁的問題）
        page.wait_for_function(
            """() => {
              const svgs = Array.from(document.querySelectorAll('svg'));
              const validSvgs = svgs.filter(s => s.getBoundingClientRect().height > 20);
              return validSvgs.length >= 1 && document.body.scrollHeight > 300;
            }""",
            timeout=30000,
        )
        page.wait_for_timeout(1200)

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

    if not raw_pdf_path.exists() or raw_pdf_path.stat().st_size < 5000:
        raise RuntimeError(f"產出的 PDF 異常過小 ({raw_pdf_path.stat().st_size if raw_pdf_path.exists() else 0} bytes)，樂譜可能未成功渲染")

    final_pages = trim_trailing_blank_page(raw_pdf_path, final_pdf_path)
    raw_pdf_path.unlink(missing_ok=True)

    meta = {
        "job_id": args.job_id,
        "title": raw_title or safe_title,
        "filename": f"{safe_title}.pdf",
        "pages": final_pages,
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved {final_pdf_path} ({final_pages} pages, {final_pdf_path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
