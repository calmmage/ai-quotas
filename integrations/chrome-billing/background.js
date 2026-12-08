import {readBillingPage} from './read.mjs';

const HOST = 'com.calmmage.ai_quotas_billing';
const ALARM = 'refresh-api-balances';
const PAGES = {
  codex: ['https://platform.openai.com/settings/organization/general', 'https://platform.openai.com/settings/organization/billing/overview'],
  claude: ['https://platform.claude.com/settings/organization', 'https://platform.claude.com/spending/billing'],
};
const delay = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds));

async function readPage(tabId, url, provider, page) {
  await chrome.tabs.update(tabId, {url});
  const until = Date.now() + 12000;
  while (Date.now() < until) {
    const tab = await chrome.tabs.get(tabId);
    if (tab.status === 'complete' && new URL(tab.url || 'about:blank').origin === new URL(url).origin) {
      const [{result} = {}] = await chrome.scripting.executeScript({target: {tabId}, func: readBillingPage, args: [[provider, page]]});
      if (result !== null && result !== undefined) return result;
    }
    await delay(500);
  }
  throw new Error(`${provider}: billing or organization information unavailable. Check the provider sign-in.`);
}

async function readProvider(provider, tabId) {
  const [organizationUrl, billingUrl] = PAGES[provider];
  const organizationId = await readPage(tabId, organizationUrl, provider, 'organization');
  const balance = await readPage(tabId, billingUrl, provider, 'billing');
  const checkedId = await readPage(tabId, organizationUrl, provider, 'organization');
  if (checkedId !== organizationId) throw new Error(`${provider}: the selected organization changed during refresh.`);
  return {provider, organizationId, balance};
}

let running;
async function refresh() {
  const tab = await chrome.tabs.create({active: false, url: 'about:blank'});
  const results = [];
  let succeeded = 0;
  try {
    for (const provider of Object.keys(PAGES)) {
      try {
        const observation = await readProvider(provider, tab.id);
        const reply = await chrome.runtime.sendNativeMessage(HOST, observation);
        if (reply.ok) succeeded++;
        results.push(reply.ok ? `${reply.account} $${observation.balance.amount.toFixed(2)}` : reply.error);
      } catch (error) {
        results.push(error.message);
      }
    }
  } finally {
    await chrome.tabs.remove(tab.id).catch(() => {});
  }
  await chrome.action.setBadgeText({text: succeeded ? String(succeeded) : '!'});
  await chrome.action.setTitle({title: results.join('\n')});
}

function runRefresh() {
  running ??= refresh().catch(error => chrome.action.setTitle({title: error.message})).finally(() => { running = null; });
}

async function start() {
  if (!await chrome.alarms.get(ALARM)) await chrome.alarms.create(ALARM, {periodInMinutes: 60});
  runRefresh();
}

chrome.runtime.onInstalled.addListener(start);
chrome.runtime.onStartup.addListener(start);
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === ALARM) runRefresh(); });
chrome.action.onClicked.addListener(runRefresh);
