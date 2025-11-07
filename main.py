# main.py  -- Aggressive lead finder + enrichment (replace your file with this)
import time
import requests
from bs4 import BeautifulSoup
import re
from urllib.parse import urlparse, urljoin
from ddgs import DDGS
from googleapiclient.discovery import build
from google.oauth2 import service_account

# ----------------- CONFIG -----------------
SERVICE_ACCOUNT_FILE = 'credentials.json'
SCOPES = ['https://www.googleapis.com/auth/spreadsheets']
SPREADSHEET_ID = '1Acdp4eoEYNHTVpqqfVG584TjafvtUCbhZvmvNfOT4Y8'  # your sheet id

creds = service_account.Credentials.from_service_account_file(SERVICE_ACCOUNT_FILE, scopes=SCOPES)
service = build('sheets', 'v4', credentials=creds)
sheet = service.spreadsheets()

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
REQUEST_TIMEOUT = 10
SLEEP_BETWEEN_REQUESTS = 1.0  # keep polite

# ----------------- HELPERS -----------------
def clean_text(t):
    return re.sub(r'\s+', ' ', (t or "")).strip()

def fetch_page(url):
    try:
        r = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        r.raise_for_status()
        return r.text
    except Exception:
        return ""

def find_mailto_and_emails_from_html(html, base_url=None):
    emails = set()
    try:
        soup = BeautifulSoup(html, "html.parser")
        # 1) mailto links
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if href.startswith("mailto:"):
                email = href.split("mailto:")[1].split("?")[0]
                emails.add(email.strip())
        # 2) plain emails in text
        text = soup.get_text(" ")
        found = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)
        for e in found:
            emails.add(e.strip())
        # 3) JSON-LD contactPoint
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                j = script.string
                if not j:
                    continue
                js_text = j
                found2 = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", js_text)
                for e in found2:
                    emails.add(e.strip())
            except Exception:
                pass
    except Exception:
        pass
    # filter common non-person emails (optional)
    filtered = [e for e in emails if not any(bad in e.lower() for bad in ["noreply@", "no-reply@", "do-not-reply@", "example.com"])]
    return list(set(filtered))

def probable_company_from_url(url):
    domain = urlparse(url).netloc.replace("www.", "")
    parts = domain.split(".")
    name = parts[0].replace("-", " ").title()
    return name

# ----------------- TEAM / ABOUT PARSERS -----------------
TEAM_KEYWORDS = ["team", "about", "people", "leadership", "our-team", "our-people", "team-members", "staff", "who-we-are"]

def find_candidate_subpages(base_url):
    out = set()
    html = fetch_page(base_url)
    soup = BeautifulSoup(html, "html.parser")
    # add common paths
    for p in ["contact", "contact-us", "about", "about-us", "team", "people", "leadership", "staff", "our-team"]:
        out.add(urljoin(base_url, "/" + p))
    # scan page for anchors with team/about
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if any(k in href.lower() for k in TEAM_KEYWORDS + ["contact", "about", "team", "people"]):
            out.add(urljoin(base_url, href))
    return [u for u in out]

def parse_team_page_for_people(html):
    """Try extract (name, title) pairs from team/about pages."""
    people = []
    soup = BeautifulSoup(html, "html.parser")
    # Look for common blocks
    # 1) elements with class containing 'team' or 'member'
    candidates = soup.find_all(attrs={"class": re.compile(r"(team|member|person|staff|profile|bio)", re.I)})
    for c in candidates:
        text = clean_text(c.get_text(" "))
        if not text:
            continue
        # find lines that look like Name + Title (heuristic: short lines)
        lines = [l.strip() for l in text.split("\n") if l.strip()]
        # try to pick name lines (one or two word lines) followed by title
        for i in range(len(lines)-1):
            if 1 <= len(lines[i].split()) <= 4 and 1 <= len(lines[i+1].split()) <= 6:
                name = lines[i]
                title = lines[i+1]
                people.append((clean_text(name), clean_text(title)))
    # 2) fallback: look for headings inside candidate blocks
    for header_tag in ["h2","h3","h4","strong","b"]:
        for h in soup.find_all(header_tag):
            name = clean_text(h.get_text())
            if not name or len(name.split())>6: 
                continue
            # try next sibling as title
            sib = h.find_next_sibling()
            title = clean_text(sib.get_text()) if sib else ""
            if title and len(title.split()) < 8:
                people.append((name, title))
    # dedupe
    uniq = []
    for p in people:
        if p not in uniq:
            uniq.append(p)
    return uniq

# ----------------- SOCIAL LINKS -----------------
def find_social_profiles(html, base_url):
    socials = {"linkedin": [], "twitter": [], "instagram": [], "facebook": []}
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "linkedin.com/company" in href or "linkedin.com/in" in href:
            socials["linkedin"].append(urljoin(base_url, href))
        if "twitter.com" in href:
            socials["twitter"].append(urljoin(base_url, href))
        if "instagram.com" in href:
            socials["instagram"].append(urljoin(base_url, href))
        if "facebook.com" in href:
            socials["facebook"].append(urljoin(base_url, href))
    # dedupe
    for k in socials:
        socials[k] = list(dict.fromkeys(socials[k]))
    return socials

# ----------------- EXTRA WEB SEARCH for emails -----------------
def extra_search_for_email(domain, company_name, max_results=5):
    """Use DDGS to search for 'company email' or 'site:domain email' to try to find addresses."""
    found = set()
    queries = [
        f'site:{domain} "@{domain.split(".")[0]}"',
        f'site:{domain} email',
        f'"{company_name}" email',
        f'"{company_name}" contact email'
    ]
    with DDGS() as ddgs:
        for q in queries:
            try:
                results = list(ddgs.text(q, max_results=max_results))
                for r in results:
                    href = r.get("href")
                    snippet = r.get("body") or ""
                    # check snippet and page for emails
                    if snippet:
                        emails = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", snippet)
                        for e in emails:
                            found.add(e)
                    if href:
                        html = fetch_page(href)
                        emails = find_mailto_and_emails_from_html(html, base_url=href)
                        for e in emails:
                            found.add(e)
            except Exception:
                pass
            time.sleep(0.5)
    return list(found)

# ----------------- MAIN FINDER -----------------
def find_deep_leads(query, num_results=12):
    print(f"\n🔍 Deep searching for: {query}\n")
    leads = []
    skip_domains = ["facebook.com", "youtube.com", "pinterest.com", "zhihu.com", "reddit.com"]
    with DDGS() as ddgs:
        results = list(ddgs.text(query, max_results=num_results))
        for r in results:
            url = r.get("href")
            if not url:
                continue
            domain = urlparse(url).netloc
            if any(sd in domain for sd in skip_domains):
                continue
            print(f"🌐 Primary: {domain}")
            try:
                page_html = fetch_page(url)
                time.sleep(SLEEP_BETWEEN_REQUESTS)
                socials = find_social_profiles(page_html, url)
                # 1) Try direct emails on homepage
                emails = find_mailto_and_emails_from_html(page_html, base_url=url)
                # 2) Try candidate subpages (contact/about/team)
                for sub in find_candidate_subpages(url):
                    html2 = fetch_page(sub)
                    if not html2:
                        continue
                    time.sleep(0.6)
                    emails += find_mailto_and_emails_from_html(html2, base_url=sub)
                    # try parse team page for names/titles
                    people = parse_team_page_for_people(html2)
                    # if found people, create leads for them (with emails if available)
                    for (name, title) in people:
                        first = name.split()[0] if name else ""
                        leads.append({
                            "Name": name,
                            "First Name": first,
                            "Company": probable_company_from_url(url),
                            "Title": title,
                            "Email": "N/A",  # we'll try to enrich below
                            "Website": url,
                            "City/State": "",
                            "Niche": query,
                            "LinkedIn": ", ".join(socials.get("linkedin", [])),
                            "Twitter": ", ".join(socials.get("twitter", [])),
                            "Instagram": ", ".join(socials.get("instagram", []))
                        })
                # dedupe & filter emails
                emails = list(dict.fromkeys([e for e in emails if not any(b in e.lower() for b in ["noreply", "no-reply", "example.com"])]))
                # If no emails, try extra web search
                if not emails:
                    company_guess = probable_company_from_url(url)
                    emails = extra_search_for_email(domain, company_guess, max_results=6)
                # If we have at least one email and no people entries above, create company-level lead
                if emails:
                    leads.append({
                        "Name": "",
                        "First Name": "",
                        "Company": probable_company_from_url(url),
                        "Title": "",
                        "Email": ", ".join(emails[:3]),
                        "Website": url,
                        "City/State": "",
                        "Niche": query,
                        "LinkedIn": ", ".join(socials.get("linkedin", [])),
                        "Twitter": ", ".join(socials.get("twitter", [])),
                        "Instagram": ", ".join(socials.get("instagram", []))
                    })
            except Exception as e:
                print("  ⚠️ Error processing", url, e)
    # final dedupe by website
    uniq = {}
    for l in leads:
        k = l.get("Website") or (l.get("Company") + l.get("Email"))
        if k not in uniq:
            uniq[k] = l
    return list(uniq.values())

# ----------------- SAVE results -----------------
def save_to_sheet(rows):
    if not rows:
        print("⚠️ No leads to save.")
        return
    values = []
    for r in rows:
        values.append([
            r.get("Name",""),
            r.get("First Name",""),
            r.get("Company",""),
            r.get("Title",""),
            r.get("Email",""),
            r.get("Website",""),
            r.get("City/State",""),
            r.get("Niche","")
        ])
    body = {"values": values}
    sheet.values().append(
        spreadsheetId=SPREADSHEET_ID,
        range="A2",
        valueInputOption="RAW",
        insertDataOption="INSERT_ROWS",
        body=body
    ).execute()
    print(f"\n✅ Saved {len(values)} rows to Google Sheet.")

# ----------------- RUN -----------------
if __name__ == "__main__":
    q = input("Enter niche & location (e.g., 'marketing agencies in California'): ")
    found = find_deep_leads(q, num_results=12)
    save_to_sheet(found)
