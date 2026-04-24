import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        
        async def handle_request(request):
            if "login" in request.url or "user" in request.url or "memo" in request.url:
                print(f"Request: {request.method} {request.url}")
        
        page.on("request", handle_request)
        
        await page.goto("https://v.flomoapp.com/login/")
        await page.fill("input[type='text']", "test@example.com")
        await page.fill("input[type='password']", "password123")
        await page.click("button:has-text('登录')")
        
        await asyncio.sleep(2)
        await browser.close()

asyncio.run(main())
