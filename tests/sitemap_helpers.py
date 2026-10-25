from xml.sax.saxutils import escape


def sitemap(urls):
    return '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + ''.join(
        '<url><loc>' + escape(u) + '</loc></url>' for u in urls if isinstance(u, str)) + '</urlset>'
