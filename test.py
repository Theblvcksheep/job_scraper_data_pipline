from playwright.sync_api import sync_playwright, Page
import pandas as pd 
import re
from bs4 import BeautifulSoup
import difflib as dif
from google import genai
from config import API_KEY
import json

model = "gemini-2.5-flash"
client = genai.Client(api_key=API_KEY)

def block_ads(route):
    # List of common ad/tracking keywords
    ad_keywords = ["google-analytics", "doubleclick", "adservice", "adsystem"]
    if any(keyword in route.request.url for keyword in ad_keywords):
        route.abort()
    else:
        route.continue_()

def extract_meta_data(meta_data:str, job_dic: dict):
    cleaned_arr = meta_data.split("|")

    data = job_dic.copy()
    for part in cleaned_arr:
        if ":" in part:
            key, value = part.split(":", 1)
            data[key.strip()] = value.strip()
        else:
            data['Job role'] = part.strip()

    raw_data = data['Date listed'].split(" ")
    data['Date listed'] = raw_data[0]
    return data

def extract_meta_name(meta_name: list[str]) -> str:
    #extract company name
    key, value = meta_name[1].split(":", 1)
    
    return meta_name[0].strip(), value.strip()

def extract_meta_link(page: Page) -> list[dict]:
    #click on click here to Apply 
    apply_btn = page.get_by_role("link", name="Click Here to Apply")
    apply_btn.wait_for(state="visible")
    apply_btn.click(force=True)

    try:
        # wait for page to load
        page.wait_for_selector(".descrip a", state="visible", timeout=5000)

        #get links 
        link_lst = page.locator(".descrip a")
        count = link_lst.count()

        print(f"Count: {count}")
        if count == 0:
            return []

        # init list of link 
        links = []
        for i in range(count):
            link = link_lst.nth(i)
            text = link.inner_text()
            link_title = " ".join(text.split()[4:]).strip()
            link_href = link.get_attribute("href")
            
            if link_href:
                links.append(
                    {
                        "Link title": link_title,
                        "Job url": link_href
                    }
                )
    
        #go back to job listing page
        page.go_back(wait_until="networkidle")
        page.wait_for_selector(".descrip")
        #page.pause()
        return links
    except Exception as e:
        #When timed out go back to listing page 
        page.go_back(wait_until="networkidle")
        page.wait_for_selector(".descrip")
        #page.pause()
        return []

def do_titles_match(title_a: str, title_b: str) -> bool:
    if not title_a or not title_b:
        return False
    
    a = title_a.lower().strip()
    b = title_b.lower().strip()

    ratio = dif.SequenceMatcher(None, a, b).ratio()

    return ratio >= 0.80

def seprate_title_and_body(chunk):
    soup = BeautifulSoup(chunk, "html.parser")

    # Pre-clean: Remove the leading empty tag if it exists
    first_p = soup.find('p')
    if first_p and not first_p.get_text(strip=True):
        first_p.decompose()

    title_tag = soup.find("p").find("strong") if soup.find("p") else None
    
    if title_tag:
        # Extract the title text
        title = title_tag.get_text().strip()
        
        # 2. Remove the title tag from the soup to isolate the "body"
        # We decompose the parent <p> if it only contained the title
        title_tag.parent.decompose()
        
        # 3. Get the remaining text as the requirements/body
        # We use a separator to keep bullet points from clumping
        body = soup.get_text(separator=" ").strip()
        
        # Clean up whitespace
        body = " ".join(body.replace('\xa0', ' ').split())
        
        return title, body
    
    return "Unknown Title", soup.get_text().strip()

def explode_section(page: Page, links: list[dict], job_dic:dict):
    """ Split links into individual rows
    """
    raw_html = page.locator(".descrip").inner_html() # raw html

    # split main description from sub descriptions
    header_test, job_test = re.split(r'<p>The\s+following\s+(?:Internship|Graduate|Learnership|Junior)\s+Opportunities.*?</p>', raw_html)

    # remove title 
    header_test = re.sub(r'<h2>.*?</h2>', '', header_test, flags=re.DOTALL)

    # remove html tags and clean whitespaces
    header_soup = BeautifulSoup(header_test, "html.parser")
    header_raw = header_soup.get_text(separator="\n").strip().replace('\xa0', " ")
    header_lines = [
        line.strip()
        for line in header_raw.splitlines()
        if line.strip()
    ]

    # return clean main description
    header_clean = " ".join(header_lines) + "\n"

    # process sub descriptions
    # split each requirement by <hr/> tags
    job_chunks = re.split(r'<hr\s*/?>', job_test)

    # explode rows
    results = []
    for chunk in job_chunks:
        sub_title, body = seprate_title_and_body(chunk)
        for link in links:
            if do_titles_match(sub_title, link.get('Link title')):
                results.append({
                    "Title": job_dic.get('Title'),
                    "Company" : job_dic.get('Company'),
                    "Location": job_dic.get('Location'),
                    "Job role": job_dic.get('Job role'),
                    "Description": header_clean + body,
                    "Date listed": job_dic.get('Date listed'),
                    "Closing date": job_dic.get('Closing date'),
                    "Source url": job_dic.get('Source url'),
                    "Job url": link.get('Job url')
                })
                break

    return results

def extract_job_details(page:Page) -> list[dict]:
    # On this site, the content is usually inside a container like '.job-details'
    page.wait_for_selector(".descrip", state="visible")

    # initalize job dictionary
    job_dic = {
        "Title": "",
        "Company" : "",
        "Location": "",
        "Job role": "",
        "Description": "",
        "Date listed": "",
        "Closing date": "",
        "Source url": page.url,
        "Job url": ""
    }
    #extract links 
    links = extract_meta_link(page)

    if len(links) == 0:
        return []
    
    #extract meta date closing and listing dates and location
    meta_data = page.locator("[class='col-sm-12 col-xs-12 remove-padding-small']").all_inner_texts()[0]
    job_dic = extract_meta_data(meta_data, job_dic)

    #extract company name and internship title
    meta_name = page.locator("[class='header-content pull-left']").all_inner_texts()[0].split("\n")
    job_dic['Title'], job_dic['Company'] = extract_meta_name(meta_name)
    
    #extract description of job listing
    results = []
    if len(links) == 1:
        page_des = page.locator(".descrip").all_inner_texts()
        job_dic['Description'] = "\n".join(page_des).strip()
        job_dic['Job url'] = links[0].get('Job url')
        results.append(job_dic)
        print(f"Meta Name: {job_dic['Description']} \n")
    else:
        results.extend(explode_section(page, links, job_dic))
    return results
def batch_filter_jobs(job_list, user_criteria):
    """
    Sends a list of jobs to Gemini and returns only the relevant ones.
    """
    # 1. Safety check for empty lists
    if not job_list:
        return []

    # 2. Optimization for a single job
    if len(job_list) == 1:
        # Optional: Direct keyword check for super speed
        # If the job title matches perfectly, just return it
        if any(word in job_list[0]['Job role'].lower() for word in ["finance", "accounting"]):
            return job_list

    # Create a simplified list for the AI to read quickly
    job_summaries = [
        {"id": i, "title": job['Job role'], "desc": job['Description'][:300]} 
        for i, job in enumerate(job_list)
    ]

    prompt = f"""
    You are an expert recruitment filter. 
    User Goals: {user_criteria}

    Jobs List:
    {json.dumps(job_summaries)}

    Identify which Job IDs are a good match. 
    Return ONLY a JSON list of integers representing the matching IDs.
    Example Output: [0, 4, 12]
    """

    try:
        response = model.generate_content(prompt)
        # Clean the response to ensure it's valid JSON
        raw_output = response.text.strip().replace('```json', '').replace('```', '')
        matching_ids = json.loads(raw_output)
        
        # Return only the jobs that the AI picked
        return [job_list[i] for i in matching_ids if i < len(job_list)]
    except Exception as e:
        print(f"Batch Filter Error: {e}")
        return job_list # Fallback: return everything if AI fails


def run():

    # Use sync_playwright as a context manager
    with sync_playwright() as p:
        # Launch the browser (headless=False lets you see the browser open)
        browser = p.chromium.launch(headless=False)
        
        # Create a new browser context (like an incognito window)
        context = browser.new_context()
        
        # Open a new page/tab
        page = context.new_page()
        
        # Navigate to a URL
        # Apply the filter to the entire page
        page.route("**/*", block_ads)
        page.goto("https://www.graduates24.com/internshipprogrammes")

        page_limit = 2

        total_job_listings = []
        print(f"Page Title: {page.title()}")
        for page_count in range(page_limit):
            page.wait_for_selector(".job-list")

            cards = page.locator("[class='job-list']")

            for i in range(cards.count()):
                card = cards.nth(i)
                title = card.locator(".job-list-content h4").inner_text()
                print(f"Job List { i } - Title: {title}")

                btn = card.locator("[class='btn btn-common btn-rm']")
                btn.wait_for(state="visible")
                btn.click(force=True)
                print("Click...")
                

                # --- START EXTRACTION ---        
                try:
                    # Call our new function
                    job_info = extract_job_details(page)
                    filter_jobs = batch_filter_jobs(job_info, "")
                    total_job_listings.extend(filter_jobs)
                    
                    
                    # Here is where you would save to Excel (e.g., sheet.append([job_info['job_title'], ...]))
                    page.pause() 
                except Exception as e:
                    print(f"Failed to extract card {i}: {e}")
                # --- END EXTRACTION --- 

                page.go_back(wait_until="networkidle")
                page.wait_for_selector(".job-list")
            
            next_page_btn = page.get_by_role("link", name="»")

            if next_page_btn.is_visible() and page_count < page_limit - 1:
                next_page_btn.click()
                page.wait_for_load_state("networkidle")
            else:
                break
        page.pause()
     
if __name__ == "__main__":
    run()