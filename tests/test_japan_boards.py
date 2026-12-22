from job_radar.japan_boards import JAPANDEV_JOB, TOKYODEV_JOB, job_links, parse_offer

LIST = """<html><body>
<a href="/companies/hennge/jobs/platform-engineer">Platform Engineer</a>
<a href="/companies/hennge/jobs/platform-engineer?ref=x">dup</a>
<a href="/companies/hennge">company page</a>
<a href="https://other.com/companies/x/jobs/y">external</a>
<a href="/jobs/devops">category</a>
</body></html>"""


def test_tokyodev_links():
    assert job_links(LIST, "https://www.tokyodev.com/jobs/devops", TOKYODEV_JOB) == [
        "https://www.tokyodev.com/companies/hennge/jobs/platform-engineer"]


def test_japandev_links():
    html = '<a href="/jobs/rakuten/rakuten-devops-engineer-6pdux9">x</a><a href="/jobs/devops">x</a><a href="/jobs">x</a>'
    assert job_links(html, "https://japan-dev.com/jobs", JAPANDEV_JOB) == [
        "https://japan-dev.com/jobs/rakuten/rakuten-devops-engineer-6pdux9"]


def test_parse_offer_title_company_and_text():
    html = """<html><head><meta property="og:title" content="Platform Engineer at HENNGE | TokyoDev"></head>
    <body><nav>menu</nav><main><h1>Platform Engineer</h1><p>No Japanese required</p><p>Fully remote</p></main>
    <script>var x=1</script></body></html>"""
    j = parse_offer(html, "https://www.tokyodev.com/companies/hennge/jobs/platform-engineer", "tokyodev", TOKYODEV_JOB)
    assert (j.title, j.company, j.location) == ("Platform Engineer", "HENNGE", "Tokyo, Japan")
    assert "No Japanese required" in j.description and "menu" not in j.description and "var x" not in j.description
    assert j.is_remote is True


def test_parse_offer_without_at_uses_slug():
    html = '<html><head><title>DevOps Engineer</title></head><body><p>Business Japanese</p></body></html>'
    j = parse_offer(html, "https://japan-dev.com/jobs/paypay-card/paypay-card-devops-x1", "japandev", JAPANDEV_JOB)
    assert j.title == "DevOps Engineer" and j.company == "Paypay Card"
