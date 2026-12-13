from pathlib import Path

FRONTEND = Path(__file__).parent


def read_asset(name):
    return (FRONTEND / name).read_text(encoding='utf-8')


def render_page():
    styles = '<style>' + read_asset('shared.css') + '</style>'
    theme = '<script>' + read_asset('theme.js') + '</script>'
    header = """<header class="site-header">
      <a class="site-brand" href="/"><span class="site-brand-dot"></span>aria2-turbo</a>
      <button type="button" class="theme-btn" onclick="toggleTheme()">深浅切换</button>
    </header>"""
    return (read_asset('monitor.html').replace('<!-- shared -->', styles + theme, 1)
            .replace('<body>', '<body>' + header, 1))
