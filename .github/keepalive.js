// Streamlit 봇이 잠들지 않게 주기적으로 열어 보고, 잠들어 있으면 깨우기 버튼을 눌러 줍니다.
// 참가자 ID를 입력하기 전에는 아무 기록도 남지 않으므로 연구 데이터에는 영향이 없습니다.
const { chromium } = require('playwright');

const urls = (process.env.URLS || '').split(/\s+/).filter(Boolean);

(async () => {
  const browser = await chromium.launch();
  let failed = 0;
  for (const url of urls) {
    const page = await browser.newPage();
    try {
      await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 90000 });
      const wake = page.getByRole('button', { name: /get this app back up/i });
      const asleep = await wake.waitFor({ timeout: 10000 }).then(() => true).catch(() => false);
      if (asleep) {
        await wake.click();
        console.log('잠들어 있어서 깨움:', url);
      }
      await page.waitForTimeout(30000);   // 앱이 뜨고 연결이 잡힐 때까지
      console.log('확인:', url, '| 제목:', await page.title());
    } catch (e) {
      failed += 1;
      console.log('실패:', url, String(e).slice(0, 200));
    }
    await page.close();
  }
  await browser.close();
  if (urls.length && failed === urls.length) process.exit(1);   // 전부 실패하면 Actions에 실패로 표시
})();
