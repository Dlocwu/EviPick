import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';

const ROOT = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.join(ROOT, 'web');
const DATA = JSON.parse(fs.readFileSync(path.join(ROOT, 'data.json'), 'utf8'));
const PORT = Number(process.env.PORT || 8000);

const DIMS = DATA.dimensions;
const DIM_LABELS = DATA.dimension_labels;
const PERSONAS = DATA.personas;
const PERSONA_BY_ID = Object.fromEntries(PERSONAS.map(p => [p.persona_id, p]));
const ITEMS = DATA.items;
const SCORES = DATA.scores;
const CATALOG_CATEGORY = { 手机: '手机', 耳机: '蓝牙耳机', 笔记本: '轻薄本', 相机: '相机', 平板: '平板', 机械键盘: '机械键盘', 扫地机器人: '扫地机器人', 咖啡机: '咖啡机' };

const KEYWORD_RULES = [
  ['cost_performance', ['划算', '便宜', '性价比', '值不值', '省钱', '低价', '折扣', '实惠']],
  ['performance', ['性能', '跑分', '参数', 'soc', '芯片', '散热', '帧率', 'cpu', 'gpu', '内存']],
  ['brand_quality', ['大牌', '品牌', '品质', '做工', '品控', '售后', '自营']],
  ['experience_reputation', ['口碑', '好评', '差评', '体验', '翻车', '避坑', '靠谱', '评测', '真实使用']],
  ['imaging', ['拍照', '影像', '视频', '相机', '画质', '镜头', '摄像', '摄影']],
  ['design', ['好看', '颜值', '设计', '手感', '外观', '轻薄']],
];
const CATEGORY_KEYWORDS = [
  ['手机', ['手机', 'iphone', '安卓', '华为', '小米', '三星', 'galaxy', 'pixel', '红米']],
  ['笔记本', ['笔记本', '笔电', 'laptop', 'macbook', '游戏本', '轻薄本', '电脑', '台式机', '计算机']],
  ['相机', ['相机', '单反', '微单', '摄像机', '运动相机', 'gopro']],
  ['耳机', ['耳机', '降噪', 'airpods', '头戴']],
  ['平板', ['平板', 'ipad', 'tablet']],
  ['机械键盘', ['机械键盘', '键盘']],
  ['扫地机器人', ['扫地机器人', '扫地机']],
  ['咖啡机', ['咖啡机']],
];
const DEFAULT_TENDENCY = { cost_performance: 3, performance: 2, brand_quality: 2, experience_reputation: 3, imaging: 2, design: 2 };
const CATEGORY_DEFAULT_TENDENCY = {
  手机: { imaging: 4, performance: 4, cost_performance: 3 },
  笔记本: { performance: 4, brand_quality: 3, cost_performance: 3 },
  相机: { imaging: 5, brand_quality: 3 },
  耳机: { experience_reputation: 4, cost_performance: 3, brand_quality: 3 },
  平板: { cost_performance: 4, experience_reputation: 3 },
  机械键盘: { cost_performance: 4, experience_reputation: 3, design: 2 },
  扫地机器人: { experience_reputation: 4, cost_performance: 3 },
  咖啡机: { experience_reputation: 4, brand_quality: 3 },
};
const BUDGET_THRESHOLDS = { 手机: [150000, 450000], 笔记本: [400000, 800000], 相机: [300000, 800000], 耳机: [50000, 150000], 平板: [200000, 500000] };
const BUDGET_LABELS = { 千元内: 100000, '1-3千': 300000, '3-5千': 500000, '5千以上': 10000000 };
const TAG_MAP = DATA.tag_map;
const FEATURE_ALIASES = {
  游戏: ['游戏', '打游戏', '电竞'],
  静音: ['静音', '安静', '声音小', '睡眠浅'],
  无线: ['无线', '蓝牙', '不插线'],
  浅色: ['浅色', '白色', '颜值', '好看'],
  办公: ['办公', '在家工作', '在家办公', '写文档', '文档', '开会', '会议', '日常办公', '办公用'],
  降噪: ['降噪', '通勤', '地铁'],
  送礼: ['送人', '送礼', '礼物'],
  拍照: ['拍照', '影像', '摄影', '相机'],
  续航: ['续航', '电池', '耐用'],
  性能: ['性能', '处理器', '芯片', '流畅'],
  轻薄: ['轻薄', '超薄', '轻巧'],
  便携: ['便携', '轻便', '好带', '带出门', '随身', '出差', '外出', '移动办公', '通勤携带'],
  佩戴: ['佩戴', '舒适'],
  音质: ['音质', '音效'],
};
const FEATURE_AUDIENCE = {
  拍照: '爱拍照记录的人', 影像: '爱拍照记录的人', 性能: '看重流畅和游戏体验的人', 续航: '经常在外怕没电的人',
  降噪: '通勤想安静的人', 无线: '不喜欢被线缠着的人', 办公: '日常办公的人', 便携: '经常带出门的人',
  轻薄: '经常带出门的人', 游戏: '常打游戏的人', 静音: '在办公室或宿舍用的人', 追剧: '爱追剧的人',
  学习: '学生党或备考的人', 旅行: '出门旅行的人', 入门: '刚入门的人', 通勤: '每天通勤的人',
  浅色: '喜欢浅色系的人', 矮轴: '想要轻薄手感的人',
};
const OPENERS = {
  jike: '先给结论：', dami: '说真的，', xiaobai: '按我看到的商品数据说，', xiankan: '别急着下单，',
  laoluo: '我跟你说，', hetongxue: '我自己的感觉是，', tim: '从画面和创作角度看，', zhuwang: '这价位得看配置，',
  aze: '先给结论，', nayan: '综合来看，',
};
const BRAND_GROUPS = [
  ['苹果', ['苹果', 'apple', 'iphone']], ['华为', ['华为', 'huawei']], ['小米', ['小米', 'xiaomi']],
  ['红米', ['红米', 'redmi']], ['iQOO', ['iqoo']], ['realme', ['realme', '真我']],
  ['联想', ['联想', 'thinkbook']], ['华硕', ['华硕', 'zenbook']], ['荣耀', ['荣耀', 'honor', 'magicbook']],
  ['索尼', ['索尼', 'sony']], ['漫步者', ['漫步者', 'edifier', 'neobuds']], ['佳能', ['佳能', 'canon']],
  ['尼康', ['尼康', 'nikon']], ['石头', ['石头']], ['科沃斯', ['科沃斯']], ['云鲸', ['云鲸']],
  ['德龙', ['德龙']], ['飞利浦', ['飞利浦', 'philips']], ['柏翠', ['柏翠']],
];
const CATEGORY_TERMS = [
  ['手机', ['手机', 'iphone', 'redmi', 'iqoo', 'realme']],
  ['蓝牙耳机', ['蓝牙耳机', '耳机', '耳麦', 'freebuds', 'buds']],
  ['轻薄本', ['轻薄本', '笔记本', '电脑', 'macbook', 'thinkbook', 'zenbook']],
  ['机械键盘', ['机械键盘', '键盘']], ['相机', ['相机', '微单', '单反']], ['平板', ['平板']],
  ['扫地机器人', ['扫地机器人', '扫地机']], ['咖啡机', ['咖啡机']],
];
const FEATURE_SYNONYMS = {
  拍照: ['拍照', '影像', '相机', '镜头'], 续航: ['续航', '电池', '耐用'], 性能: ['性能', '处理器', '芯片', '流畅'],
  降噪: ['降噪'], 轻薄: ['轻薄', '超薄', '轻巧'], 便携: ['便携', '轻便', '轻一点', '轻点', '好带', '带出门', '随身', '出差', '外出', '移动办公', '通勤携带'], 静音: ['静音'], 办公: ['办公', '写文档', '文档', '开会', '会议', '日常办公', '办公用'],
  游戏: ['游戏'], 通勤: ['通勤'], 旅行: ['旅行'], 追剧: ['追剧'], 学习: ['学习'], 佩戴: ['佩戴', '舒适'], 音质: ['音质', '音效'],
};
const ATTR_PATTERNS = [
  ['续航', ['续航', '电池']], ['拍照', ['拍照', '影像', '相机', '镜头']], ['降噪', ['降噪']],
  ['音质', ['音质', '音效', 'hifi']], ['佩戴', ['佩戴', '舒适', '入耳', '半入耳']], ['性能', ['性能', '处理器', '芯片', '游戏']],
  ['屏幕', ['屏幕', '高刷', '显示']], ['便携', ['轻薄', '便携', '重量', '小巧']], ['外观', ['外观', '颜值', '设计']],
];

const sessions = new Map();
const jobs = new Map();
const hex = n => crypto.randomBytes(n / 2).toString('hex');
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const round2 = v => Math.round(v * 100) / 100;
const has = (text, word) => text.includes(word.toLowerCase());

function extractTendency(text) {
  const content = String(text || '').toLowerCase();
  const out = Object.fromEntries(DIMS.map(d => [d, 0]));
  for (const [dim, words] of KEYWORD_RULES) {
    for (const word of words) if (content.includes(word)) out[dim] = Math.min(out[dim] + 2, 10);
  }
  return out;
}
function detectCategory(text) {
  const content = String(text || '').toLowerCase();
  for (const [category, words] of CATEGORY_KEYWORDS) {
    if (words.some(word => content.includes(word))) return category;
  }
  return null;
}
function inferPriceSensitivity(budget, category) {
  if (budget == null) return null;
  const [low, high] = BUDGET_THRESHOLDS[category] || [100000, 300000];
  if (budget <= low) return 'high';
  if (budget <= high) return 'medium';
  return 'low';
}
function applyText(profile, text) {
  const extracted = extractTendency(text);
  for (const dim of DIMS) {
    if (extracted[dim] > 0) profile.tendency[dim] = round2(clamp((profile.tendency[dim] || 0) + extracted[dim], 0, 10));
  }
  if (!profile.category) profile.category = detectCategory(text);
}
function applyTags(profile, tags) {
  for (const tag of tags) {
    const dim = TAG_MAP[tag];
    if (dim) profile.tendency[dim] = round2(clamp((profile.tendency[dim] || 0) + 5, 0, 10));
  }
}
function needsColdStart(profile, text) {
  const tendency = extractTendency(text);
  const hasTendency = DIMS.some(d => (profile.tendency[d] || 0) > 0 || tendency[d] > 0);
  if (hasTendency) return false;
  const hasCategory = Boolean(profile.category || detectCategory(text));
  const hasBudget = profile.price_sensitivity != null;
  if (hasCategory && hasBudget) return false;
  if (profile.selected_persona_id) return false;
  return true;
}
function dominantDimension(persona) {
  return DIMS.reduce((best, dim) => (Number(persona.weights[dim] || 0) > Number(persona.weights[best] || 0) ? dim : best), DIMS[0]);
}
function defaultTendency(profile) {
  const base = { ...(CATEGORY_DEFAULT_TENDENCY[profile.category] || DEFAULT_TENDENCY) };
  if (profile.price_sensitivity === 'high') base.cost_performance = (base.cost_performance || 0) + 2;
  else if (profile.price_sensitivity === 'low') base.brand_quality = (base.brand_quality || 0) + 2;
  else if (profile.price_sensitivity === 'medium') base.experience_reputation = (base.experience_reputation || 0) + 1;
  return base;
}
function ensureDiversity(top, scored, minCoverage = 3) {
  const selected = top.slice();
  const covered = new Set(selected.map(e => e.dominant_dimension));
  for (const candidate of scored) {
    if (covered.size >= minCoverage) break;
    if (selected.some(e => e.persona_id === candidate.persona_id) || covered.has(candidate.dominant_dimension)) continue;
    for (let i = selected.length - 1; i >= 0; i--) {
      const dim = selected[i].dominant_dimension;
      if (selected.filter(e => e.dominant_dimension === dim).length > 1) {
        selected[i] = candidate;
        covered.add(candidate.dominant_dimension);
        break;
      }
    }
  }
  return selected.sort((a, b) => b.match_score - a.match_score || a.persona_id.localeCompare(b.persona_id));
}
function matchPersonas(profile, topN = 5) {
  let tendency = Object.fromEntries(DIMS.map(d => [d, round2(clamp(Number(profile.tendency[d] || 0), 0, 10))]));
  let userVector = DIMS.map(d => tendency[d]);
  let userNorm = Math.sqrt(userVector.reduce((s, v) => s + v * v, 0));
  const usingDefault = userNorm === 0;
  if (usingDefault) {
    tendency = defaultTendency(profile);
    userVector = DIMS.map(d => tendency[d] || 0);
    userNorm = Math.sqrt(userVector.reduce((s, v) => s + v * v, 0));
  }
  const scored = PERSONAS.map(persona => {
    const roleVector = DIMS.map(d => Number(persona.weights[d] || 0));
    const roleNorm = Math.sqrt(roleVector.reduce((s, v) => s + v * v, 0)) || 1;
    let score = userNorm > 0 ? userVector.reduce((s, v, i) => s + v * roleVector[i], 0) / (userNorm * roleNorm) : 0;
    if (profile.category) {
      if (persona.categories.includes(profile.category)) score += 0.15;
      else if (persona.categories.includes('全品类数码')) score += 0.05;
      else score -= 0.05;
    }
    const costWeight = Number(persona.weights.cost_performance || 0);
    if (profile.price_sensitivity === 'high' && costWeight >= 8) score += 0.10;
    else if (profile.price_sensitivity === 'low' && costWeight <= 5) score += 0.05;
    return { ...persona, dominant_dimension: dominantDimension(persona), match_score: Math.round(score * 10000) / 10000 };
  }).sort((a, b) => b.match_score - a.match_score || a.persona_id.localeCompare(b.persona_id));
  let top = scored.slice(0, topN);
  if (topN && top.length === topN) top = ensureDiversity(top, scored, 3);
  return top;
}
function parseChineseNumber(raw) {
  const digits = { 零: 0, 〇: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9 };
  const text = String(raw || '').trim();
  if (!text) return null;
  const short = text.match(/^([一二两三四五六七八九])(万|千)([一二三四五六七八九])$/);
  if (short) {
    const base = digits[short[1]] * (short[2] === '万' ? 10000 : 1000);
    const tail = digits[short[3]] * (short[2] === '万' ? 1000 : 100);
    return base + tail;
  }
  let total = 0;
  let section = 0;
  let number = 0;
  for (const char of text) {
    if (Object.prototype.hasOwnProperty.call(digits, char)) {
      number = digits[char];
    } else if (char === '十') {
      section += (number || 1) * 10;
      number = 0;
    } else if (char === '百') {
      section += (number || 1) * 100;
      number = 0;
    } else if (char === '千') {
      section += (number || 1) * 1000;
      number = 0;
    } else if (char === '万') {
      total += (section + number) * 10000;
      section = 0;
      number = 0;
    } else {
      return null;
    }
  }
  return total + section + number;
}
function extractChineseBudget(text) {
  const content = String(text || '');
  const match = content.match(/(?:预算|价位|价格|不超过|最多|控制在|大概|约|有|封顶|低于|少于|降到|减到)\s*([零〇一二两三四五六七八九十百千万]+)(?:\s*(?:元|块))?/)
    || content.match(/([零〇一二两三四五六七八九十百千万]+)\s*(?:元|块)(?:\s*(?:以内|以下|左右|上下|预算))?/);
  if (!match) return null;
  const value = parseChineseNumber(match[1]);
  return value && value > 0 ? value * 100 : null;
}
function extractBudgetMax(text) {
  let m = text.match(/(?:预算|价位|价格|大概|左右|不超过|控制在|最多|封顶|低于|少于|降到|减到)\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(万|千|[wWkK])?\s*(?:元|块)?/);
  if (!m) m = text.match(/[¥￥]?\s*(\d+(?:\.\d+)?)\s*(万|千|[wWkK])?\s*(?:元|块)?\s*(?:以内|以下|左右|封顶|之内|内)/);
  if (!m) m = text.match(/(\d+(?:\.\d+)?)\s*(万|千|[wWkK])/);
  if (!m) return extractChineseBudget(text);
  let value = parseFloat(m[1]);
  const unit = (m[2] || '').toLowerCase();
  if (unit === '万' || unit === 'w') value *= 10000;
  else if (unit === '千' || unit === 'k') value *= 1000;
  return Math.round(value * 100);
}
function extractBudgetAround(text) {
  const content = String(text || '');
  const m = content.match(/(?:预算|价位|价格|大概)?\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(万|千|[wWkK])?\s*(?:元|块)?\s*(?:左右|上下|附近)/);
  if (!m) return /左右|上下|附近/.test(content) ? extractChineseBudget(content) : null;
  let value = parseFloat(m[1]);
  const unit = (m[2] || '').toLowerCase();
  if (unit === '万' || unit === 'w') value *= 10000;
  else if (unit === '千' || unit === 'k') value *= 1000;
  return Math.round(value * 100);
}
function extractFeatures(text) {
  const content = String(text || '').toLowerCase();
  const out = [];
  for (const [feature, aliases] of Object.entries(FEATURE_ALIASES)) {
    if (aliases.some(alias => content.includes(alias.toLowerCase()))) out.push(feature);
  }
  return [...new Set(out)];
}
function shortModel(title) {
  let text = String(title || '').trim();
  if (!text) return '这款';
  text = text.replace(/\s*\([^)]*\)\s*/g, ' ').replace(/\s+/g, ' ').trim();
  if (text.includes(' - ')) text = text.split(' - ')[0].trim();
  text = text.replace(/\s+\d+\s*(?:GB|TB)\b.*$/i, '').trim();
  if (text.length > 34) {
    const comma = text.split(',')[0].trim();
    if (comma.length >= 12) text = comma;
  }
  if (text.length > 44 && text.includes(' ')) {
    let out = '';
    for (const word of text.split(' ')) {
      const next = out ? `${out} ${word}` : word;
      if (next.length > 44) break;
      out = next;
    }
    if (out) text = out;
  }
  text = text.replace(/\s*(?:标准版|官方标配|全新|国行)\s*$/i, '').trim();
  return text || String(title).trim();
}
function moneyText(cents, currency) {
  if (!Number.isInteger(cents) || cents < 0) return '价格待确认';
  const code = String(currency || 'USD').toUpperCase();
  const amount = cents / 100;
  const number = Number.isInteger(amount) ? String(amount) : String(amount.toFixed(2)).replace(/0+$/, '').replace(/\.$/, '');
  const formats = { CNY: `${number} 元`, USD: `$${number}`, EUR: `€${number}`, GBP: `£${number}`, HKD: `HK$${number}`, JPY: `${number} 日元` };
  return (formats[code] || `${code} ${number}`).toString();
}
function itemFeatures(item) {
  return Array.isArray(item.features) ? item.features.map(f => String(f).trim()).filter(Boolean).slice(0, 3) : [];
}
function advantageText(item, dominant) {
  const features = itemFeatures(item);
  if (features.length >= 2) return `${features[0]}和${features[1]}`;
  if (features.length === 1) return features[0];
  return DIM_LABELS[dominant] || '综合表现';
}
function audienceText(item, dominant) {
  const features = itemFeatures(item);
  if (!features.length) return `想要${DIM_LABELS[dominant] || '综合体验'}稳妥一点的人`;
  if (features.length >= 2) {
    if (new Set(features.slice(0, 2)).size === 2 && features.slice(0, 2).includes('拍照') && features.slice(0, 2).includes('性能')) return '对综合体验有要求的人';
    const parts = features.slice(0, 2).map(f => (FEATURE_AUDIENCE[f] || `看重${f}的人`).replace(/的人$/, ''));
    return `${parts.join('、')}的人`;
  }
  return FEATURE_AUDIENCE[features[0]] || `看重${features[0]}的人`;
}
function priceGap(top, other) {
  const a = top.current_price_cents, b = other.current_price_cents;
  if (!Number.isInteger(a) || !Number.isInteger(b) || a <= b) return null;
  if (String(top.currency || 'USD').toUpperCase() !== String(other.currency || 'USD').toUpperCase()) return null;
  return a - b;
}
function naturalAnswer(persona, recs) {
  if (!recs.length) return '';
  const dominant = dominantDimension(persona);
  const picked = recs.slice(0, 3);
  const top = picked[0];
  const topName = shortModel(top.title);
  const lead = picked.length === 1 ? '我优先推荐' : picked.length === 2 ? '这两款里我优先推荐' : '这三款里我优先推荐';
  const sentences = [`${lead} ${topName}，${moneyText(top.current_price_cents, top.currency)}，核心优势是${advantageText(top, dominant)}，适合${audienceText(top, dominant)}。`];
  picked.slice(1).forEach((rec, index) => {
    const name = shortModel(rec.title);
    const gap = priceGap(top, rec);
    const saving = gap ? `，比${topName}省${moneyText(gap, rec.currency)}` : '';
    const prefix = index === 0 ? '另一个备选是' : '第三款备选是';
    sentences.push(`${prefix} ${name}，${moneyText(rec.current_price_cents, rec.currency)}${saving}，核心优势是${advantageText(rec, dominant)}，适合${audienceText(rec, dominant)}。`);
  });
  if (persona.catchphrase) sentences.unshift(`${persona.catchphrase}。`);
  return sentences.join('');
}
const LLM_API_KEY = (process.env.DEEPSEEK_API_KEY || '').trim();
const LLM_MODEL = (process.env.EVIPICK_LLM_MODEL || 'deepseek-chat').trim();
const LLM_BASE_URL = (process.env.EVIPICK_LLM_BASE_URL || 'https://api.deepseek.com').trim().replace(/\/+$/, '');
function llmAllowedNumbers({ recs, message, summary, oldRecs }) {
  const exact = new Set();
  const approx = new Set();
  const add = (value, priceLike = false) => {
    if (!Number.isFinite(value)) return;
    const rounded = Math.round(value * 100) / 100;
    exact.add(rounded);
    if (priceLike) approx.add(rounded);
  };
  for (const rec of recs || []) if (Number.isInteger(rec.current_price_cents)) add(rec.current_price_cents / 100, true);
  for (let i = 0; i < (recs || []).length; i += 1) {
    for (let j = i + 1; j < (recs || []).length; j += 1) {
      const a = recs[i].current_price_cents, b = recs[j].current_price_cents;
      if (Number.isInteger(a) && Number.isInteger(b)) add(Math.abs(a - b) / 100, true);
    }
  }
  for (const rec of oldRecs || []) if (Number.isInteger(rec.current_price_cents)) add(rec.current_price_cents / 100, true);
  for (const text of [message, summary]) {
    for (const m of String(text || '').matchAll(/\d+(?:\.\d+)?/g)) add(parseFloat(m[0]));
  }
  return { exact, approx: [...approx] };
}
function llmAnswerLooksValid(text, ctx) {
  const answer = String(text || '').trim();
  if (!answer || answer.length > 520) return false;
  if (/ebay|知乎/i.test(answer)) return false;
  if (/超了|超出预算|超预算/.test(answer)) return false;
  const { exact, approx } = llmAllowedNumbers(ctx);
  const pricePatterns = [/(\d+(?:\.\d+)?)\s*(?:元|美元|USD)/g, /\$\s*(\d+(?:\.\d+)?)/g];
  for (const pattern of pricePatterns) {
    for (const m of answer.matchAll(pattern)) {
      const value = Math.round(parseFloat(m[1]) * 100) / 100;
      if (!exact.has(value) && !approx.some(candidate => Math.abs(candidate - value) <= 0.6)) return false;
    }
  }
  return true;
}
function buildLlmMessages({ persona, recs, message, mode, summary = '', oldRecs = [], previousUser = '' }) {
  const dominant = dominantDimension(persona);
  const recLabels = ['主推（必须优先推荐）', '备选 1', '备选 2'];
  const recLines = recs.map((rec, index) => {
    const parts = [`${index + 1}. ${rec.title}`, moneyText(rec.current_price_cents, rec.currency)];
    if (rec.condition) parts.push(`成色${rec.condition}`);
    const features = itemFeatures(rec);
    if (features.length) parts.push(`标签：${features.join('、')}`);
    return `${recLabels[index] || `候选 ${index + 1}`}：${parts.join(' | ')}`;
  });
  const system = [
    `你是 EviPick 的带货博主角色回复 Agent，当前角色「${persona.name}」。`,
    `[Persona] 人设：${persona.tagline || ''}；口头禅：${persona.catchphrase || ''}（自然融入一次即可，不要硬塞）；说话风格：${persona.voice || ''}；偏好维度：${DIM_LABELS[dominant] || ''}。`,
    '[Behavior] 只根据下面给出的候选商品和用户消息回答，不改变候选集合、价格和事实。候选列表已经按角色偏好排好序：第 1 款就是主推，必须优先推荐第 1 款，第 2、3 款作为备选并严格按第 2 款、第 3 款的顺序介绍，不能改推别的款或调整顺序。候选里可能同时有人民币和美元商品，只有同币种的两款才提价差，不要跨币种换算或比较。条件调整时先用一句自然的话回应用户的新条件，再按“主推 + 备选”介绍本轮候选（只有一款就直说这款符合条件）；普通追问时直接回答用户问题，不要机械重复三款；首次推荐时按“优先推荐 + 备选 + 价差 + 核心优势 + 适合人群”说清楚。',
    '[Language] 口语化、短句、像真人博主聊天；不要用“按你刚调的条件（…）重新筛了一遍”这种模板句；价格按候选列表的币种写法原样引用（人民币写“2899 元”，美元写“$39.99”），不要换算币种，不要四舍五入；不要分点、不要标题、不要 Markdown；整体控制在 3-4 句内。',
    '[Constraint] 不得编造价格、参数、型号或卖点；没有返回口碑、销量、评价数据，禁止说“口碑稳、好评多、销量高、评价好”这类无依据结论；只能引用候选列表里的标题、价格、成色、标签和卖家信息；提到的每个价格必须来自候选列表或两款价差；候选列表里的商品都已满足当前预算和条件，不要说某款超预算或不符合条件；没有返回的信息就说这次没返回，不替它下结论；承接上一轮时只能引用上一轮用户原话，不要自行补充用户没说过的话；如果候选与用户明确要求明显不符，不要硬推；不要提 eBay 或知乎。',
  ].join('\n');
  const lines = [`用户消息：${message}`, `本轮类型：${{ recommend: '首次/重新推荐', adjustment: '条件调整', followup: '继续追问' }[mode] || mode}`];
  if (summary) lines.push(`本轮条件：${summary}`);
  if (previousUser && previousUser !== message && (mode === 'adjustment' || mode === 'recommend')) {
    lines.push(`上一轮用户原话：${String(previousUser).slice(0, 160)}`);
  }
  if (mode === 'adjustment' && oldRecs.length) {
    lines.push(`上一轮推荐：${oldRecs.slice(0, 3).map(r => shortModel(r.title)).join('、')}`);
  }
  lines.push('当前候选（已按角色偏好排序，只能从这里选）：');
  lines.push(...(recLines.length ? recLines : ['（无）']));
  if (mode === 'followup') lines.push('要求：直接回答用户这个问题；如问续航/拍照/降噪等具体参数，只能引用候选里的标签，没写就明说没返回。');
  if (mode === 'adjustment') lines.push('要求：先自然回应用户调整后的条件，再介绍本轮候选；必须先说“主推（第 1 款）”再说“备选 1（第 2 款）”“备选 2（第 3 款）”，不要调换顺序；不要出现“重新筛了一遍”这种机械说法。');
  if (mode === 'recommend') lines.push('要求：必须先说“主推（第 1 款）”再说“备选 1（第 2 款）”“备选 2（第 3 款）”，不要调换顺序；说清价格、核心优势、适合人群，同币种有价差可顺带说省多少。');
  return [{ role: 'system', content: system }, { role: 'user', content: lines.join('\n') }];
}
async function llmPersonaReply(ctx) {
  if (!LLM_API_KEY || !ctx.persona || !ctx.recs || !ctx.recs.length) return null;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 25000);
  try {
    const response = await fetch(`${LLM_BASE_URL}/chat/completions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${LLM_API_KEY}` },
      body: JSON.stringify({
        model: LLM_MODEL,
        messages: buildLlmMessages(ctx),
        temperature: 0.45,
        max_tokens: 420,
        stream: false,
      }),
      signal: controller.signal,
    });
    if (!response.ok) return null;
    const data = await response.json();
    const text = data?.choices?.[0]?.message?.content;
    if (!llmAnswerLooksValid(text, ctx)) {
      console.warn('[llm] reply rejected by validator', JSON.stringify(String(text || '').slice(0, 300)));
      return null;
    }
    return String(text).trim();
  } catch {
    return null;
  } finally {
    clearTimeout(timer);
  }
}
// ---------------------------------------------------------------------------
// eBay Browse API 商品源：线上优先实时调用，失败或无结果时回退本地商品目录
// ---------------------------------------------------------------------------
const EBAY_ENV = (process.env.EBAY_ENVIRONMENT || 'sandbox').trim().toLowerCase();
const EBAY_PREFIX = EBAY_ENV === 'sandbox' ? 'EBAY_SANDBOX_' : 'EBAY_PRODUCTION_';
const EBAY_CLIENT_ID = (process.env[EBAY_PREFIX + 'CLIENT_ID'] || process.env.EBAY_CLIENT_ID || '').trim();
const EBAY_CLIENT_SECRET = (process.env[EBAY_PREFIX + 'CLIENT_SECRET'] || process.env.EBAY_CLIENT_SECRET || '').trim();
const EBAY_ENABLED = Boolean(EBAY_CLIENT_ID && EBAY_CLIENT_SECRET);
const EBAY_BASE_URL = (process.env.EBAY_API_BASE_URL || (EBAY_ENV === 'sandbox' ? 'https://api.sandbox.ebay.com' : 'https://api.ebay.com')).replace(/\/+$/, '');
const EBAY_MARKETPLACE_ID = (process.env.EBAY_MARKETPLACE_ID || 'EBAY_US').trim().toUpperCase();
const DATA_SOURCE = EBAY_ENABLED ? 'ebay_browse_api' : 'mock_ebay';
const CNY_PER_USD = Number(process.env.EVIPICK_CNY_PER_USD || 7.2) || 7.2;

const EBAY_CATEGORY_QUERIES = {
  手机: ['unlocked phone', 'smartphone'],
  蓝牙耳机: ['wireless earbuds', 'headphones'],
  轻薄本: ['laptop', 'notebook', 'macbook'],
  相机: ['digital camera', 'camera'],
  平板: ['tablet', 'ipad'],
  机械键盘: ['mechanical keyboard'],
  扫地机器人: ['robot vacuum'],
  咖啡机: ['coffee machine', 'espresso machine'],
};
const EBAY_CATEGORY_MATCH = {
  手机: /iphone|phone|galaxy|pixel|smartphone|redmi|xiaomi|huawei|oneplus|oppo|vivo|realme|honor|moto|nokia/i,
  蓝牙耳机: /headphone|earbud|earphone|airpods|\btws\b|\bbuds\b|headset/i,
  轻薄本: /laptop|notebook|macbook|chromebook|ultrabook|thinkpad|ideapad/i,
  相机: /camera|mirrorless|dslr|camcorder|gopro/i,
  平板: /tablet|ipad|\btab\b/i,
  机械键盘: /mechanical/i,
  扫地机器人: /vacuum|robot/i,
  咖啡机: /coffee|espresso|latte|cappuccino/i,
};
const EBAY_OFF_CATEGORY_RE = /\b(bodysuit|onesie|bunting|hoodie|fleece|baby|newborn|infant|toddler|clothing|apparel|shirt|t-shirt|pants|trousers|dress|skirt|shoes?|sneakers?|jacket|coat|socks?|hat|underwear|lingerie|swimsuit|costume|toy|toys|book|books|pillow|blanket|bedding|mattress|furniture|sofa|chair|table|supplement|vitamin|jewelry|necklace|bracelet|ring|earring|perfume|makeup|skincare|shampoo|food|snack|drink|wine|tea|lined|journal|notepad|notebooks? \d+ pages)\b/i;
const EBAY_JUNK_RE = /\b(test|testing|tested|sandbox|multi-sku|member checkout|create probe|relist|sample|dummy|mock|placeholder|probe|demo)\b/i;
const EBAY_ACCESSORY_RE = /\b(case|cover|sleeve|backpack|bag|keycap|keycaps|charger|cable|adapter|stand|holder|screen protector|skin|strap|mount|tripod|dock|hub|mouse pad|desk pad|keyboard mat|laptop mat|wrist rest|lens cap|cleaning|replacement|repair|graphics tablet|drawing tablet|pen tablet|so-dimm|dimm|memory module|ddr[345]|laptop ram|notebook ram)\b/i;
const EBAY_PLACEHOLDER_RE = /(placehold\.co|fyptest|demo unit|placeholder\.com|via\.placeholder)/i;
const EBAY_BRAND_QUERY = {
  苹果: 'Apple', 华为: 'Huawei', 小米: 'Xiaomi', 红米: 'Redmi', iQOO: 'iQOO', realme: 'realme',
  联想: 'Lenovo', 华硕: 'ASUS', 荣耀: 'Honor', 索尼: 'Sony', 漫步者: 'Edifier', 佳能: 'Canon',
  尼康: 'Nikon', 石头: 'Roborock', 科沃斯: 'Ecovacs', 云鲸: 'Narwal', 德龙: 'DeLonghi',
  飞利浦: 'Philips', 柏翠: 'Petrus',
};
const EBAY_KNOWN_BRANDS = [
  ['Apple', /\b(apple|iphone|ipad|macbook)\b/i], ['Samsung', /\b(samsung|galaxy)\b/i],
  ['Sony', /\bsony\b/i], ['JBL', /\bjbl\b/i], ['Nothing', /\bnothing\b/i], ['HP', /\bhp\b/i],
  ['Dell', /\bdell\b/i], ['Lenovo', /\b(lenovo|thinkpad|thinkbook|ideapad)\b/i],
  ['ASUS', /\b(asus|zenbook|rog)\b/i], ['Huawei', /\bhuawei\b/i], ['Xiaomi', /\b(xiaomi|redmi)\b/i],
  ['Google', /\b(google|pixel)\b/i], ['Canon', /\bcanon\b/i], ['Nikon', /\bnikon\b/i],
  ['Ninja', /\bninja\b/i], ['DeLonghi', /\bdelonghi\b/i], ['Philips', /\bphilips\b/i],
  ['Roborock', /\broborock\b/i], ['Ecovacs', /\becovacs\b/i], ['Edifier', /\bedifier\b/i],
  ['Bose', /\bbose\b/i], ['Sennheiser', /\bsennheiser\b/i], ['Anker', /\b(anker|soundcore)\b/i],
  ['Logitech', /\blogitech\b/i], ['Razer', /\brazer\b/i], ['Keychron', /\bkeychron\b/i],
  ['LifeImpree', /\blifeimpree\b/i],
];
const EBAY_FEATURE_RULES = [
  ['降噪', /\b(noise[-\s]?cancel\w*|anc)\b/i],
  ['无线', /\b(wireless|bluetooth|tws)\b/i],
  ['拍照', /\b(camera|4k|megapixel|\d+\s*mp|photo|video)\b/i],
  ['续航', /\b(battery|mah|\d+\s*hours?|long[- ]lasting)\b/i],
  ['轻薄', /\b(thin|lightweight|light weight|slim|ultrabook|ultralight|ultra light|zenbook|thinkbook|magicbook|redmibook|macbook|swift|gram)\b|轻薄|超薄/i],
  ['便携', /\b(portable|compact|mini|foldable|thin|lightweight|light weight|slim|ultrabook|ultralight|macbook|thinkbook|zenbook|magicbook|redmibook)\b|轻薄|便携/i],
  ['性能', /\b(pro|max|ultra|plus|rtx|ryzen|core i[579]|snapdragon|helio|16gb ram|32gb ram)\b/i],
  ['游戏', /\b(gaming|game|rgb)\b/i],
  ['办公', /\b(office|business|latitude|thinkpad|thinkbook|omnibook|convertible|notebook)\b|办公/i],
  ['音质', /\b(hifi|stereo|bass|audio|sound)\b/i],
  ['佩戴', /\b(in-ear|over-ear|earbuds|headset)\b/i],
];
const EBAY_DEFAULT_FEATURES = {
  手机: ['拍照'], 蓝牙耳机: ['无线'], 轻薄本: ['办公'], 相机: ['拍照'],
  平板: ['便携'], 机械键盘: ['办公'], 扫地机器人: ['静音'], 咖啡机: ['办公'],
};

let ebayTokenCache = { token: '', expiresAt: 0 };
async function ebayAccessToken() {
  if (ebayTokenCache.token && Date.now() < ebayTokenCache.expiresAt) return ebayTokenCache.token;
  const credentials = Buffer.from(`${EBAY_CLIENT_ID}:${EBAY_CLIENT_SECRET}`).toString('base64');
  const response = await fetch(`${EBAY_BASE_URL}/identity/v1/oauth2/token`, {
    method: 'POST',
    headers: { Authorization: `Basic ${credentials}`, 'Content-Type': 'application/x-www-form-urlencoded', Accept: 'application/json' },
    body: new URLSearchParams({ grant_type: 'client_credentials', scope: 'https://api.ebay.com/oauth/api_scope' }),
    signal: AbortSignal.timeout(12000),
  });
  if (!response.ok) throw new Error(`eBay OAuth ${response.status}`);
  const data = await response.json();
  if (!data || !data.access_token) throw new Error('eBay OAuth missing token');
  const lifetime = Number(data.expires_in) || 7200;
  ebayTokenCache = { token: data.access_token, expiresAt: Date.now() + Math.max(60, lifetime - 60) * 1000 };
  return data.access_token;
}
async function ebayApiGet(path, params = {}) {
  const token = await ebayAccessToken();
  const url = new URL(EBAY_BASE_URL + path);
  for (const [key, value] of Object.entries(params)) if (value != null) url.searchParams.set(key, String(value));
  const response = await fetch(url, {
    headers: { Authorization: `Bearer ${token}`, Accept: 'application/json', 'X-EBAY-C-MARKETPLACE-ID': EBAY_MARKETPLACE_ID },
    signal: AbortSignal.timeout(12000),
  });
  if (!response.ok) throw new Error(`eBay API ${response.status}`);
  return response.json();
}
function ebayConditionText(condition) {
  const text = String(condition || '').trim();
  if (!text) return '';
  if (/^new/i.test(text)) return '全新';
  if (/refurb/i.test(text)) return '翻新';
  if (/used|pre-owned/i.test(text)) return '二手';
  if (/parts|not working/i.test(text)) return '配件/故障';
  return text;
}
function cleanHtml(value, limit = 600) {
  return String(value || '')
    .replace(/<(script|style)[^>]*>[\s\S]*?<\/\1>/gi, ' ')
    .replace(/<[^>]+>/g, ' ')
    .replace(/&nbsp;/g, ' ')
    .replace(/&amp;/g, '&')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, limit);
}
function ebayModelKey(title) {
  return String(title || '').toLowerCase()
    .replace(/^(fyp|new|renewed)\s*[-:]?\s*/i, '')
    .replace(/\b\d+\s*(gb|tb)\b/g, ' ')
    .replace(/\b\d{5,}\b/g, ' ')
    .replace(/\b(black|white|silver|blue|gray|grey|gold|green|purple|red|pink|midnight|starlight|titanium|graphite|unlocked|new|sealed|factory|cdma|gsm)\b/g, ' ')
    .replace(/[^a-z0-9\u4e00-\u9fff]+/g, ' ')
    .trim();
}
function ebayFamilyKey(title) {
  return ebayModelKey(title).split(' ').filter(Boolean).slice(0, 4).join(' ');
}
function mapEbaySummary(raw, category) {
  if (!raw || !raw.itemId) return null;
  const title = String(raw.title || '').trim().replace(/^fyp\s*[-–—:]?\s*/i, '').trim();
  const price = raw.price || {};
  const value = parseFloat(price.value);
  if (!title || !Number.isFinite(value) || value < 0) return null;
  const currency = String(price.currency || 'USD').toUpperCase();
  const usdCents = Math.round(value * 100);
  const cnyCents = currency === 'USD' ? Math.round(usdCents * CNY_PER_USD) : usdCents;
  if (EBAY_JUNK_RE.test(title) || /^mobile phones$/i.test(title)) return null;
  if (EBAY_ACCESSORY_RE.test(title) || EBAY_OFF_CATEGORY_RE.test(title)) return null;
  if (EBAY_PLACEHOLDER_RE.test(title)) return null;
  const categoryMatch = EBAY_CATEGORY_MATCH[category];
  if (categoryMatch && !categoryMatch.test(title)) return null;
  const seller = raw.seller || {};
  const shipping = Array.isArray(raw.shippingOptions) && raw.shippingOptions[0] ? (raw.shippingOptions[0].shippingCost || {}) : {};
  const shippingValue = parseFloat(shipping.value);
  const summaryImage = (raw.image && raw.image.imageUrl) || (Array.isArray(raw.thumbnailImages) && raw.thumbnailImages[0] && raw.thumbnailImages[0].imageUrl) || null;
  return {
    sku_id: String(raw.itemId), title, brand: '', color: null, aspects: {}, category,
    current_price_cents: usdCents, cny_price_cents: cnyCents, currency,
    condition: ebayConditionText(raw.condition), raw_condition: raw.condition || '',
    shop_name: seller.username || null,
    seller_feedback_percentage: seller.feedbackPercentage != null ? Number(seller.feedbackPercentage) : null,
    seller_feedback_score: seller.feedbackScore != null ? Number(seller.feedbackScore) : null,
    shipping_cost_cents: Number.isFinite(shippingValue) ? Math.round(shippingValue * 100) : null,
    shipping_currency: shipping.currency ? String(shipping.currency).toUpperCase() : null,
    material_url: raw.itemAffiliateWebUrl || raw.itemWebUrl || null,
    source_url: raw.itemAffiliateWebUrl || raw.itemWebUrl || null,
    img_url: summaryImage,
    description: '',
    observed_at: new Date().toISOString(),
    source: 'ebay_browse_api',
    price_scope: 'listing_price_excludes_shipping_and_checkout_adjustments',
    features: [],
    _has_image: Boolean(summaryImage),
  };
}
function selectEbayCandidates(items, limit = 8) {
  const byId = new Map();
  for (const item of items) if (!byId.has(item.sku_id)) byId.set(item.sku_id, item);
  const groups = new Map();
  for (const item of byId.values()) {
    const key = ebayModelKey(item.title) || item.sku_id;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  const kept = [];
  for (const group of groups.values()) {
    group.sort((a, b) => (Number(b._has_image) - Number(a._has_image)) || (a.current_price_cents - b.current_price_cents));
    const chosen = [group[0]];
    if (group.length > 1) {
      const highest = group.slice(1).sort((a, b) => b.current_price_cents - a.current_price_cents)[0];
      if (highest && highest.sku_id !== group[0].sku_id && highest.current_price_cents !== group[0].current_price_cents) chosen.push(highest);
      else {
        const next = group.find(entry => entry.sku_id !== group[0].sku_id);
        if (next) chosen.push(next);
      }
    }
    kept.push(...chosen);
  }
  kept.sort((a, b) => Number(b._has_image) - Number(a._has_image));
  return kept.slice(0, limit);
}
function normalizeEbayAspects(detail) {
  const aspects = {};
  const sources = [detail.localizedAspects, detail.product && detail.product.aspects];
  for (const source of sources) {
    if (!Array.isArray(source)) continue;
    for (const entry of source) {
      if (!entry || !entry.name || !entry.value) continue;
      if (!(entry.name in aspects)) aspects[String(entry.name)] = String(entry.value);
    }
  }
  return aspects;
}
async function imageUrlReachable(url) {
  if (!url) return false;
  try {
    const response = await fetch(url, { method: 'GET', headers: { Range: 'bytes=0-0' }, signal: AbortSignal.timeout(3500) });
    try { if (response.body && typeof response.body.cancel === 'function') await response.body.cancel(); } catch {}
    if (!(response.ok || response.status === 206)) return false;
    const type = String(response.headers.get('content-type') || '').toLowerCase();
    return !type || type.startsWith('image/');
  } catch {
    return false;
  }
}
async function firstReachableImage(urls) {
  const seenHosts = new Set();
  for (const url of urls || []) {
    if (!url) continue;
    let host = '';
    try { host = new URL(url).host; } catch { continue; }
    if (seenHosts.has(host)) continue;
    seenHosts.add(host);
    if (await imageUrlReachable(url)) return url;
  }
  return null;
}
async function enrichEbayCandidates(items) {
  await Promise.all(items.map(async item => {
    try {
      const detail = await ebayApiGet('/buy/browse/v1/item/' + encodeURIComponent(item.sku_id));
      if (!detail) return;
      const aspects = normalizeEbayAspects(detail);
      item.aspects = aspects;
      item.brand = String(detail.brand || aspects.Brand || '').trim();
      item.color = detail.color || aspects.Color || null;
      item.description = cleanHtml(detail.description);
      const additional = (detail.additionalImages || []).map(entry => entry && entry.imageUrl).filter(Boolean);
      const detailImage = (detail.image && detail.image.imageUrl) || additional[0] || null;
      item.additional_images = additional.slice(0, 4);
      item.img_url = await firstReachableImage([detailImage, ...additional, item.img_url]);
      item._has_image = Boolean(item.img_url);
      item._imageChecked = true;
      const seller = detail.seller || {};
      if (seller.feedbackPercentage != null) item.seller_feedback_percentage = Number(seller.feedbackPercentage);
      if (seller.feedbackScore != null) item.seller_feedback_score = Number(seller.feedbackScore);
      if (seller.username) item.shop_name = seller.username;
      if (!item.condition && detail.condition) item.condition = ebayConditionText(detail.condition);
      if (!item.raw_condition && detail.condition) item.raw_condition = detail.condition;
    } catch {
      // 详情补充失败不阻断已有搜索候选
    }
  }));
  await Promise.all(items.map(async item => {
    if (item._imageChecked) return;
    item._imageChecked = true;
    item.img_url = await firstReachableImage([item.img_url]);
    item._has_image = Boolean(item.img_url);
  }));
  return items.filter(item => item._has_image && !EBAY_PLACEHOLDER_RE.test(`${item.description} ${item.img_url || ''}`));
}
function parseScreenInches(entry) {
  const aspectText = Object.entries(entry.aspects || {})
    .filter(([key]) => /screen|display|size/i.test(key)).map(([, value]) => String(value)).join(' ');
  const hay = `${entry.title || ''} ${aspectText}`;
  const m = hay.match(/\b(\d{1,2}(?:\.\d)?)\s*(?:"|”|inch(?:es)?\b|in\.?\b)/i);
  if (m) {
    const value = parseFloat(m[1]);
    if (value >= 7 && value <= 20) return value;
  }
  return null;
}
function parseRamGb(entry) {
  const aspectText = Object.entries(entry.aspects || {})
    .filter(([key]) => /ram|memory/i.test(key)).map(([, value]) => String(value)).join(' ');
  const hay = `${entry.title || ''} ${aspectText}`;
  const patterns = [/\b(\d{1,2})\s*GB\s*(?:RAM|DDR\d?|LPDDR\d?|SDRAM|memory)\b/i, /\b(?:RAM|memory)\s*[:：]?\s*(\d{1,2})\s*GB\b/i];
  for (const pattern of patterns) {
    const m = hay.match(pattern);
    if (m) return parseInt(m[1], 10);
  }
  return null;
}
function demandFitScore(entry, features, category) {
  const tags = entry.features || [];
  let score = 0;
  for (const feature of features || []) if (tags.includes(feature)) score += 20;
  if (category === '轻薄本' && ((features || []).includes('轻薄') || (features || []).includes('便携'))) {
    const hay = `${entry.title || ''} ${Object.values(entry.aspects || {}).join(' ')}`.toLowerCase();
    if (/\b(thin|light|lightweight|light weight|slim|ultrabook|ultralight|ultra light|zenbook|thinkbook|magicbook|redmibook|macbook|swift|gram)\b|轻薄|超薄/.test(hay)) score += 24;
    else score -= 60;
    const screen = parseScreenInches(entry);
    if (screen != null) {
      if (screen <= 14.5) score += 16;
      else if (screen >= 15.5) score -= 40;
    }
    const ram = parseRamGb(entry);
    if (ram != null) {
      if (ram >= 16) score += 14;
      else if (ram <= 8) score -= 30;
    }
  }
  return score;
}
function deriveEbayFeatures(item) {
  const hay = `${item.title} ${Object.values(item.aspects || {}).join(' ')} ${item.description || ''}`;
  const tags = [];
  for (const [tag, pattern] of EBAY_FEATURE_RULES) if (pattern.test(hay)) tags.push(tag);
  if (item.category === '轻薄本') {
    const screen = parseScreenInches(item);
    if (screen != null && screen <= 14.5) tags.push('便携');
  }
  if (!tags.length) tags.push(...(EBAY_DEFAULT_FEATURES[item.category] || []));
  return [...new Set(tags)].slice(0, 4);
}
function ebayKnownBrand(item) {
  const hay = `${item.brand || ''} ${item.title || ''}`;
  for (const [name, pattern] of EBAY_KNOWN_BRANDS) if (pattern.test(hay)) return name;
  const brand = String(item.brand || '').trim();
  if (brand && !/unbranded|generic/i.test(brand)) return brand;
  return '';
}
function scoreEbayItems(items, persona, features = [], boost = false) {
  const sortedPrices = [...new Set(items.map(item => item.current_price_cents))].sort((a, b) => a - b);
  const scored = items.map(item => {
    const hay = `${item.title} ${item.description || ''} ${Object.values(item.aspects || {}).join(' ')}`.toLowerCase();
    const brand = ebayKnownBrand(item);
    item.brand = brand || item.brand || '';
    item.features = deriveEbayFeatures(item);
    const priceRank = sortedPrices.indexOf(item.current_price_cents);
    const cost = sortedPrices.length > 1 ? round2(10 * (1 - priceRank / (sortedPrices.length - 1))) : 5;
    let performance = 5;
    if (/\b(pro|max|ultra|plus|rtx|ryzen|core i[579]|snapdragon|helio|5g|16gb ram|32gb ram)\b/.test(hay)) performance += 1.5;
    if (/\b(i[579]|ultra [579]|m[1-4]|12gb|16gb|24gb|32gb|1tb|2tb)\b/.test(hay)) performance += 1.5;
    let brandQuality = 5;
    if (brand) brandQuality += 2;
    if (/new|sealed/i.test(item.raw_condition || item.condition || '')) brandQuality += 1;
    const feedback = Number(item.seller_feedback_percentage);
    if (feedback >= 99) brandQuality += 2; else if (feedback >= 95) brandQuality += 1;
    let reputation = 5;
    if (brand) reputation += 1;
    if (feedback >= 95) reputation += 1.5;
    if (Number(item.seller_feedback_score) >= 500) reputation += 1;
    let imaging = 5;
    if (/\b(camera|48mp|50mp|64mp|108mp|12mp|triple camera|dual camera|zeiss|leica|4k video)\b/.test(hay)) imaging += 2.5;
    if (brand === 'Apple' || brand === 'Samsung' || brand === 'Sony') imaging += 0.5;
    let design = 5;
    if (/\b(slim|thin|lightweight|aluminum|titanium|compact|foldable|design)\b/.test(hay)) design += 1.5;
    if (/\b(pro|ultra|max)\b/.test(hay)) design += 0.5;
    const dims = {
      cost_performance: round2(clamp(cost, 0, 10)),
      performance: round2(clamp(performance, 0, 10)),
      brand_quality: round2(clamp(brandQuality, 0, 10)),
      experience_reputation: round2(clamp(reputation, 0, 10)),
      imaging: round2(clamp(imaging, 0, 10)),
      design: round2(clamp(design, 0, 10)),
    };
    let score = DIMS.reduce((sum, dim) => sum + Number(persona.weights[dim] || 0) * dims[dim], 0);
    score += demandFitScore(item, features, item.category);
    return { item, score, dims };
  });
  scored.sort((a, b) => b.score - a.score || b.dims.cost_performance - a.dims.cost_performance);
  return scored;
}
async function fetchEbayRecs(session, persona, { category, budget, budgetMin = null, features = [], excluded = [], requiredBrand = null, boost = false } = {}) {
  if (!EBAY_ENABLED) return [];
  const cat = category || CATALOG_CATEGORY[session.profile.category] || canonicalCategory(session.profile.category) || canonicalCategory(session.pending_message);
  const queries = EBAY_CATEGORY_QUERIES[cat];
  if (!queries || !queries.length) return [];
  const maxUsdCents = Number.isInteger(budget) ? Math.floor(budget / CNY_PER_USD) : null;
  const summaries = [];
  const seen = new Set();
  for (const query of queries.slice(0, 3)) {
    try {
      const params = { q: query, limit: 30 };
      if (Number.isInteger(maxUsdCents)) params.filter = `price:[0..${(maxUsdCents / 100).toFixed(2)}],priceCurrency:USD`;
      const payload = await ebayApiGet('/buy/browse/v1/item_summary/search', params);
      for (const raw of payload.itemSummaries || []) {
        const mapped = mapEbaySummary(raw, cat);
        if (!mapped || seen.has(mapped.sku_id)) continue;
        seen.add(mapped.sku_id);
        summaries.push(mapped);
      }
    } catch {
      // 单个检索词失败不影响其它检索词
    }
  }
  if (!summaries.length) return [];
  let pool = summaries.filter(item => (budget == null || item.cny_price_cents <= budget) && (budgetMin == null || item.cny_price_cents >= budgetMin));
  if (pool.length > 2) {
    const prices = [...new Set(pool.map(item => item.current_price_cents))].sort((a, b) => a - b);
    const median = prices[Math.floor(prices.length / 2)];
    if (median > 0) pool = pool.filter(item => item.current_price_cents >= median * 0.3);
  }
  if (requiredBrand) {
    const aliases = brandAliases(requiredBrand).map(term => String(term).toLowerCase());
    if (EBAY_BRAND_QUERY[requiredBrand]) aliases.push(EBAY_BRAND_QUERY[requiredBrand].toLowerCase());
    pool = pool.filter(item => {
      const hay = `${item.brand || ''} ${item.title || ''}`.toLowerCase();
      return aliases.some(alias => alias && hay.includes(alias));
    });
  }
  for (const term of excluded) {
    const aliases = brandAliases(term).map(value => String(value).toLowerCase());
    pool = pool.filter(item => {
      const hay = `${item.brand || ''} ${item.title || ''}`.toLowerCase();
      return !aliases.some(alias => alias && hay.includes(alias));
    });
  }
  if (!pool.length) return [];
  pool = selectEbayCandidates(pool, 12);
  pool = await enrichEbayCandidates(pool);
  if (!pool.length) return [];
  const ranked = scoreEbayItems(pool, persona, features, boost);
  const picked = [];
  const seenModels = new Set();
  for (const entry of ranked) {
    const key = ebayFamilyKey(entry.item.title) || entry.item.sku_id;
    if (seenModels.has(key)) continue;
    seenModels.add(key);
    picked.push(entry);
    if (picked.length >= 6) break;
  }
  return picked.map(({ item, score }) => ({
    rank: 0, sku_id: item.sku_id, title: item.title, material_url: item.material_url ?? null,
    currency: item.currency || 'USD', condition: item.condition || '全新', img_url: item.img_url || null,
    shop_name: item.shop_name ?? null, brand: item.brand || '', color: item.color ?? null, aspects: item.aspects || {},
    features: item.features || [], source: 'ebay_browse_api', price_scope: item.price_scope,
    observed_at: item.observed_at, shipping_currency: item.shipping_currency || item.currency || 'USD',
    current_price_cents: item.current_price_cents, original_price_cents: null,
    shipping_cost_cents: item.shipping_cost_cents ?? 0,
    _score: score, _category: cat,
  }));
}
function formatPersonaCards(candidates) {
  const lines = ['按你的需求，为你挑了这 5 位带货博主（回复序号或名字选择一位）：'];
  candidates.forEach((entry, index) => {
    lines.push(`${index + 1}. ${entry.name} — ${entry.tagline}（擅长：${(entry.categories || []).join('/') || '全品类'}）口头禅：${entry.catchphrase || ''}`);
  });
  return lines.join('\n');
}
function coldStartQuickReplies() {
  return { kind: 'cold_start_questions', questions: DATA.cold_start_questions };
}
function personaQuickReplies(candidates) {
  return {
    kind: 'persona_selection',
    options: candidates.map((entry, index) => ({
      index: index + 1, persona_id: entry.persona_id, name: entry.name, tagline: entry.tagline,
      avatar: `/avatars/${entry.persona_id}.jpg`, catchphrase: entry.catchphrase, tags: entry.tags,
      dominant_dimension: entry.dominant_dimension, match_score: entry.match_score, reply: String(index + 1),
    })),
  };
}
function parseTagAnswers(message) {
  const tags = Object.keys(TAG_MAP).filter(label => message.includes(label));
  let budget = null;
  for (const [label, cents] of Object.entries(BUDGET_LABELS)) if (message.includes(label)) { budget = cents; break; }
  if (budget == null) budget = extractBudgetMax(message);
  return { tags, budget };
}
function parsePersonaSelection(message, candidates) {
  if (!candidates.length) return null;
  const text = String(message || '').trim();
  if (!text) return null;
  if (['你帮我选', '你选', '随便', '第一个', '第1个', '就第一个'].some(p => text.includes(p))) return candidates[0].persona_id;
  const lowered = text.toLowerCase();
  for (let i = 0; i < candidates.length; i++) {
    const n = i + 1;
    if (text === String(n) || text.includes(`选${n}`) || text.includes(`第${n}`)) return candidates[i].persona_id;
  }
  for (const entry of candidates) {
    if ((entry.name && text.includes(entry.name)) || (entry.persona_id && lowered.includes(entry.persona_id))) return entry.persona_id;
  }
  return null;
}
function brandAliases(term) {
  const lowered = String(term || '').trim().toLowerCase();
  if (!lowered) return [];
  for (const [canonical, aliases] of BRAND_GROUPS) {
    if (lowered === canonical.toLowerCase() || aliases.some(a => lowered === a.toLowerCase() || lowered.includes(a.toLowerCase()) || a.toLowerCase().includes(lowered))) return aliases;
  }
  return [term];
}
function detectBrand(text) {
  const lowered = String(text || '').toLowerCase();
  for (const [canonical, aliases] of BRAND_GROUPS) if (aliases.some(a => lowered.includes(a.toLowerCase()))) return canonical;
  return null;
}
function recordMatches(rec, terms) {
  const haystack = `${rec.brand || ''} ${rec.title || ''} ${rec.shop_name || ''}`.toLowerCase();
  return terms.some(term => term && haystack.includes(String(term).toLowerCase()));
}
function canonicalCategory(value) {
  const text = String(value || '').toLowerCase();
  if (!text) return null;
  for (const [category, terms] of CATEGORY_TERMS) if (terms.some(t => text.includes(t.toLowerCase()))) return category;
  return null;
}
function buildLocalRecs(session, persona, { category, budget, budgetMin = null, features = [], excluded = [], requiredBrand = null, boost = false } = {}) {
  const cat = category || CATALOG_CATEGORY[session.profile.category] || canonicalCategory(session.profile.category) || canonicalCategory(session.pending_message);
  if (!cat) return [];
  let pool = ITEMS.filter(item => item.category === cat && (budget == null || item.current_price_cents <= budget) && (budgetMin == null || item.current_price_cents >= budgetMin));
  if (requiredBrand) {
    const aliases = brandAliases(requiredBrand);
    pool = pool.filter(item => recordMatches(item, aliases));
  }
  for (const term of excluded) {
    const aliases = brandAliases(term);
    pool = pool.filter(item => !recordMatches(item, aliases));
  }
  const ranked = pool.map(item => {
    const dims = SCORES[item.sku_id] || {};
    const score = DIMS.reduce((sum, dim) => sum + Number(persona.weights[dim] || 0) * Number(dims[dim] ?? 5), 0) + demandFitScore(item, features, cat);
    return { item, score };
  }).sort((a, b) => b.score - a.score || ((SCORES[b.item.sku_id]?.cost_performance || 0) - (SCORES[a.item.sku_id]?.cost_performance || 0)));
  return ranked.slice(0, 5).map(({ item, score }) => ({
    rank: 0, sku_id: item.sku_id, title: item.title, material_url: item.material_url ?? null,
    currency: item.currency || 'CNY', condition: item.condition || '全新', img_url: item.img_url || null,
    shop_name: item.shop_name ?? null, brand: item.brand || '', color: item.color ?? null, aspects: item.aspects || {},
    features: item.features || [], source: item.source || 'mock_ebay', price_scope: item.price_scope ?? null,
    observed_at: item.observed_at || '2026-12-18T00:00:00', shipping_currency: item.shipping_currency || 'CNY',
    current_price_cents: item.current_price_cents, original_price_cents: item.original_price_cents ?? null,
    shipping_cost_cents: item.shipping_cost_cents ?? 0,
    _score: score, _category: cat,
  }));
}
async function buildRecs(session, persona, opts = {}) {
  const live = EBAY_ENABLED ? await fetchEbayRecs(session, persona, opts).catch(() => []) : [];
  const local = buildLocalRecs(session, persona, opts);
  const merged = [...live, ...local].map(rec => ({ rec, score: Number(rec._score) || 0 }));
  merged.sort((a, b) => b.score - a.score);
  const seen = new Set();
  const picked = [];
  for (const entry of merged) {
    const rec = entry.rec;
    const key = String(rec.title || '').toLowerCase().replace(/\s+/g, ' ').trim();
    if (!key || seen.has(key)) continue;
    seen.add(key);
    picked.push(rec);
    if (picked.length >= 3) break;
  }
  return picked.map((rec, index) => {
    const { _score, _category, ...clean } = rec;
    return { ...clean, rank: index + 1 };
  });
}
function personaPayload(persona) {
  return { persona_id: persona.persona_id, name: persona.name, tagline: persona.tagline, catchphrase: persona.catchphrase, voice: persona.voice };
}
function makeReply(session, { answer, stage, intent = 'open_ended', recs = [], quickReplies = null, persona = null, goal = null }) {
  const dataSource = recs.some(rec => rec.source === 'ebay_browse_api') ? 'ebay_browse_api' : (recs.length ? 'mock_ebay' : DATA_SOURCE);
  const trace = {
    data_source: dataSource, route: 'persona', workflow_stage: stage,
    goal: goal || { category: session.profile.category || '', keyword: session.pending_message || '', platform: 'ebay', currency: recs[0]?.currency || 'CNY', budget_max_cents: session.budget_max_cents ?? null, features: session.request_features || [] },
    recommendations: recs, tools: [], evidence: { tools: {} }, llm: {},
  };
  if (quickReplies) trace.quick_replies = quickReplies;
  if (persona) trace.persona = personaPayload(persona);
  return { session_id: session.session_id, turn_id: session.turns.length + 1, intent, answer, verified: true, issues: [], trace };
}
function presentPersonas(session) {
  const candidates = matchPersonas(session.profile, 5);
  session.candidates = candidates;
  session.awaiting_selection = true;
  session.awaiting_cold_start = false;
  return {
    answer: formatPersonaCards(candidates), stage: 'awaiting_persona_selection',
    quickReplies: personaQuickReplies(candidates),
  };
}
function coldStartReply(session) {
  const lines = ['为了给你推荐合适的带货博主，先问两个小问题（直接回复即可）：'];
  DATA.cold_start_questions.forEach((q, i) => lines.push(`${i + 1}. ${q.question}  ${q.options.map(o => o.label).join(' / ')}`));
  return { answer: lines.join('\n'), stage: 'awaiting_persona_cold_start', quickReplies: coldStartQuickReplies() };
}
function extractBudgetMin(text) {
  let m = text.match(/(?:预算|价位|价格|高于|大于|超过|至少)?\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(万|千|[wWkK])?\s*(?:元|块)?\s*(?:以上|起|往上)/);
  if (!m) m = text.match(/(?:高于|大于|超过|至少)\s*[¥￥]?\s*(\d+(?:\.\d+)?)\s*(万|千|[wWkK])?\s*(?:元|块)?/);
  if (!m) return null;
  let value = parseFloat(m[1]);
  const unit = (m[2] || '').toLowerCase();
  if (unit === '万' || unit === 'w') value *= 10000;
  else if (unit === '千' || unit === 'k') value *= 1000;
  return Math.round(value * 100);
}
function parseAdjustment(session, message) {
  const text = String(message || '').trim();
  if (!text) return null;
  const adj = { budget: null, budgetMin: null, budgetAround: null, features: [], exclude: [], requiredBrand: null, category: null, reset: false, priceDown: false };
  const category = canonicalCategory(text);
  const current = CATALOG_CATEGORY[session.profile.category] || canonicalCategory(session.profile.category) || canonicalCategory(session.pending_message);
  if (category && ((current && category !== current) || (current == null && /换成|改看|改买|看看|想买|要买|买个|买台|买一部/.test(text)) || /换成|改看|改买|换个品类/.test(text))) {
    adj.category = category; adj.reset = true;
  }
  const around = extractBudgetAround(text);
  if (around != null) {
    adj.budgetAround = around;
    adj.budgetMin = Math.round(around * 0.7);
    adj.budget = Math.round(around * 1.3);
  } else {
    const budgetMin = extractBudgetMin(text);
    if (budgetMin != null) adj.budgetMin = budgetMin;
    let budget = extractBudgetMax(text);
    if (budgetMin != null && !/以内|以下|封顶|左右|之内|内|到|至/.test(text)) budget = null;
    if (budget != null) adj.budget = budget;
  }
  if (adj.budget == null && adj.budgetMin == null && /便宜|降价|太贵|贵了|省钱|预算低|低一点|少一点|划算点/.test(text) && session.last_recommendations.length) {
    const top = session.last_recommendations[0].current_price_cents;
    if (Number.isInteger(top) && top > 0) {
      let target = Math.floor((top * 0.9) / 10000) * 10000;
      if (target >= top) target = Math.max(100, top - 100);
      adj.budget = target; adj.priceDown = true;
    }
  }
  const brand = detectBrand(text);
  if (brand && !/不要|排除|不考虑|别要/.test(text) && /只看|只要|就要|要|想买|想要|买/.test(text)) adj.requiredBrand = brand;
  for (const match of text.matchAll(/(?:不要|排除|不考虑|去掉|别要|除了)\s*([A-Za-z0-9\u4e00-\u9fa5]{1,10})/g)) {
    let term = match[1].trim();
    for (const suffix of ['的', '了', '款', '品牌']) if (term.endsWith(suffix) && term.length > suffix.length) term = term.slice(0, -suffix.length);
    if (!term || ['太贵', '贵', '便宜', '超预算', '预算', '钱', '太'].includes(term) || /元|块|预算/.test(term)) continue;
    if (Object.entries(FEATURE_SYNONYMS).some(([f, syns]) => term === f || syns.includes(term))) continue;
    adj.exclude.push(term);
  }
  const isQuestion = /怎么样|如何|吗|呢|多少|什么|哪个好|值得|有没有|强不强|好不好|行不行|为什么/.test(text);
  const hasPref = /想要|我要|要个|更看重|看重|偏向|侧重|主要|希望|需要|优先|注重|在意|喜欢|好一点|好点|强一点|强点|好一些|强一些|带|要有/.test(text);
  if (!isQuestion || hasPref) {
    for (const [feature, syns] of Object.entries(FEATURE_SYNONYMS)) {
      if (syns.some(s => text.toLowerCase().includes(s.toLowerCase()))) adj.features.push(feature);
    }
  }
  if (adj.budget != null || adj.budgetMin != null || adj.budgetAround != null || adj.features.length || adj.exclude.length || adj.requiredBrand || adj.category) return adj;
  return null;
}
function adjustmentSummary(adj, session) {
  const parts = [];
  if (adj.category) parts.push(`换成${adj.category}`);
  if (Number.isInteger(session.budget_around_cents)) parts.push(`预算${Math.round(session.budget_around_cents / 100)}元左右`);
  else if (Number.isInteger(session.budget_min_cents) && Number.isInteger(session.budget_max_cents)) parts.push(`预算${Math.round(session.budget_min_cents / 100)}-${Math.round(session.budget_max_cents / 100)}元`);
  else if (Number.isInteger(session.budget_min_cents)) parts.push(`预算${Math.round(session.budget_min_cents / 100)}元以上`);
  else if (adj.budget != null && Number.isInteger(session.budget_max_cents)) parts.push(`预算${Math.round(session.budget_max_cents / 100)}元以内`);
  if (session.adjust_features.length) parts.push(`要${session.adjust_features.join('、')}`);
  if (session.required_brand) parts.push(`只看${session.required_brand}`);
  if (session.excluded_terms.length) parts.push(`不要${session.excluded_terms.join('、')}`);
  return parts.length ? parts.join(' + ') : '新条件';
}
function priceDownAnswer(persona, recs) {
  const opener = OPENERS[persona.persona_id] || '';
  const top = recs[0];
  const topCents = top.current_price_cents;
  const cheaper = recs.slice(1).filter(r => Number.isInteger(r.current_price_cents) && Number.isInteger(topCents) && r.current_price_cents < topCents);
  if (!cheaper.length) return `${opener}${shortModel(top.title)} ${moneyText(topCents, top.currency)} 已经是这几款里最低的了，再往下没查到更合适的；预算确实卡得紧，可以把要求放宽一点再告诉我。`;
  const best = cheaper.reduce((a, b) => (a.current_price_cents <= b.current_price_cents ? a : b));
  const gap = topCents - best.current_price_cents;
  const saving = gap > 0 ? `，比${shortModel(top.title)}省${moneyText(gap, best.currency)}` : '';
  const dominant = dominantDimension(persona);
  return `${opener}想再省一点可以看 ${shortModel(best.title)}，${moneyText(best.current_price_cents, best.currency)}${saving}，核心优势是${advantageText(best, dominant)}，适合${audienceText(best, dominant)}。`;
}
function compareAnswer(persona, recs, text) {
  const opener = OPENERS[persona.persona_id] || '';
  if (recs.length < 2) return `${opener}目前只筛出一款，没得对比；想看看别的方向可以告诉我预算或品类。`;
  const map = { 一: 0, 1: 0, 二: 1, 2: 1, 三: 2, 3: 2 };
  const indexes = [...text.matchAll(/第([一二三123])/g)].map(m => map[m[1]]).filter((v, i, arr) => v != null && v < recs.length && arr.indexOf(v) === i);
  let first = 0, second = 1;
  if (indexes.length >= 2) [first, second] = indexes;
  else if (indexes.length === 1) { first = indexes[0]; second = [0, 1, 2].find(i => i !== first && i < recs.length); }
  const a = recs[first], b = recs[second];
  const aName = shortModel(a.title), bName = shortModel(b.title);
  const dominant = dominantDimension(persona);
  const details = [];
  if (Number.isInteger(a.current_price_cents) && Number.isInteger(b.current_price_cents) && a.current_price_cents !== b.current_price_cents) {
    details.push(`${aName} 和 ${bName} 差 ${moneyText(Math.abs(a.current_price_cents - b.current_price_cents), a.currency)}`);
  }
  details.push(`${aName} 核心优势是${advantageText(a, dominant)}，${bName} 是${advantageText(b, dominant)}`);
  const preferred = recs[Math.min(first, second)];
  return `${opener}${details.join('；')}。按我的排序更偏向 ${shortModel(preferred.title)}；预算优先的话就挑更便宜的那款。`;
}
function attributeAnswer(persona, recs, text) {
  const opener = OPENERS[persona.persona_id] || '';
  let target = 0;
  const map = { 一: 0, 1: 0, 二: 1, 2: 1, 三: 2, 3: 2 };
  const indexes = [...text.matchAll(/第([一二三123])/g)].map(m => map[m[1]]).filter(v => v != null && v < recs.length);
  if (indexes.length) target = indexes[0];
  else if (/最便宜|最低价/.test(text)) target = recs.reduce((best, rec, i) => (rec.current_price_cents < recs[best].current_price_cents ? i : best), 0);
  else if (/最贵/.test(text)) target = recs.reduce((best, rec, i) => (rec.current_price_cents > recs[best].current_price_cents ? i : best), 0);
  const rec = recs[target];
  const name = shortModel(rec.title);
  const price = moneyText(rec.current_price_cents, rec.currency);
  const features = itemFeatures(rec);
  const lowered = text.toLowerCase();
  const attr = ATTR_PATTERNS.find(([, keys]) => keys.some(k => lowered.includes(k)));
  if (attr) {
    const [label, keys] = attr;
    const matched = features.filter(f => keys.some(k => f.toLowerCase().includes(k)));
    if (matched.length) return `${opener}${name} 的${label}标签是「${matched.join('」「')}」，${price}；更细的参数这次没返回，我不乱补。`;
    return `${opener}这次返回的信息里没写 ${name} 的${label}表现，只有${features.length ? features.join('、') : '基础商品信息'}这些标签，我不替它下结论；要是在意${label}，我可以再帮你对比同价位另一款。`;
  }
  const dominant = dominantDimension(persona);
  if (/为什么|推荐/.test(text)) return `${opener}我把它排第一，是按${DIM_LABELS[dominant] || '综合体验'}来选的：${name} ${price}，核心优势是${advantageText(rec, dominant)}，适合${audienceText(rec, dominant)}。`;
  const condition = rec.condition ? `，成色${rec.condition}` : '';
  return `${opener}${name} ${price}${condition}，标签是${features.length ? features.join('、') : '暂无'}；按我的偏好它在几款里排第一，更细的参数这次没返回，我不乱补。你想比续航、拍照还是降噪，直接说就行。`;
}
function followupAnswer(persona, recs, message) {
  const text = String(message || '').trim();
  if (!text || !recs.length) return null;
  if (/换成|改买|想买|要买|买个|买台|买一部|重新选|有没有.*推荐/.test(text)) return null;
  if (/还有其他|还有别的|还有吗|换一款|换个款|再来一款|更多款/.test(text)) {
    const opener = OPENERS[persona.persona_id] || '';
    return `${opener}目前按你的条件筛出来的就是这几款：${recs.slice(0, 3).map(r => shortModel(r.title)).join('、')}，暂时没有更多可替换的了；想换方向的话，直接告诉我预算或品类就行。`;
  }
  if (/对比|比一下|比一比|比呢|哪个好|怎么选|区别|差别|和.{1,12}比/.test(text)) return compareAnswer(persona, recs, text);
  if (/续航|电池|拍照|影像|相机|镜头|降噪|音质|音效|佩戴|舒适|性能|处理器|芯片|屏幕|高刷|轻薄|便携|重量|颜值|外观|怎么样|如何|值得|为什么|优点|缺点|适合|好不好|可以买吗|行不行/.test(text)) return attributeAnswer(persona, recs, text);
  return null;
}
const REQUIREMENT_SYSTEM_PROMPT = `你是 EviPick 的需求完整性判断器。根据用户这句话判断是否已经足够开始商品搜索。
只输出一个 JSON 对象，不要 Markdown、不要解释，格式：
{"decision":"execute"|"clarify"|"not_applicable","missing_dimension":"缺失维度或null","question":"需要追问的一个问题或null","reason":"简要原因"}
规则：
- 普通寒暄、致谢、与购物无关：not_applicable。
- 缺少会决定候选是否可用的关键信息，且这些信息会把候选分裂成互不兼容或用途完全不同的集合：clarify，并且只问一个最关键的问题。
- 典型需要追问：没有商品品类或用途（例如“想买点东西”）；买电脑或笔记本没有说明主要用途（办公上网、游戏、设计剪辑、编程开发等）；缺少目标设备型号、接口标准或适配对象。
- 预算、品牌、颜色、排序偏好、耳机类型等只影响排序或偏好，不应因此阻止搜索；用户说“随便看看”“预算不限”时也不要追问。
- 品类和核心用途已经足够开始搜索时返回 execute；不要把完整回答放进 question。`;
function parseJsonObject(value) {
  const text = String(value || '').trim().replace(/^```(?:json)?\s*/i, '').replace(/```$/, '').trim();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    const start = text.indexOf('{');
    const end = text.lastIndexOf('}');
    if (start >= 0 && end > start) {
      try {
        return JSON.parse(text.slice(start, end + 1));
      } catch {
        return null;
      }
    }
    return null;
  }
}
function fallbackRequirementCheck(message) {
  const text = String(message || '').trim();
  if (!text) return { decision: 'execute', question: null };
  if (!/(买|购|推荐|选|预算|价位|想要|需要|换成|改看|换个|有没有)/.test(text)) {
    return { decision: 'not_applicable', question: null };
  }
  const category = canonicalCategory(text) || detectCategory(text);
  if (!category && /(买点东西|买点|想买点|有什么推荐|推荐点|随便看看|想买什么|买什么)/.test(text)) {
    return { decision: 'clarify', missing_dimension: '商品品类或用途', question: '你主要想买哪一类东西，或者打算用来做什么？' };
  }
  const computer = category === '轻薄本' || category === '笔记本';
  const usage = /(办公|游戏|设计|剪辑|编程|开发|学习|上网|追剧|便携|出差|渲染|建模|财务|会计|工程|影音|娱乐|写文档|文档|开会|会议|写代码|程序)/.test(text);
  if (computer && !usage) {
    return { decision: 'clarify', missing_dimension: '核心用途', question: '这台电脑主要用来做什么？比如办公上网、游戏、设计剪辑还是编程开发？' };
  }
  return { decision: 'execute', question: null };
}
async function assessRequirement(message) {
  const text = String(message || '').trim();
  if (!text) return { decision: 'execute', question: null };
  const fallback = fallbackRequirementCheck(text);
  if (fallback.decision !== 'execute') return fallback;
  if (!LLM_API_KEY) return fallback;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 12000);
  try {
    const response = await fetch(`${LLM_BASE_URL}/chat/completions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${LLM_API_KEY}` },
      body: JSON.stringify({
        model: LLM_MODEL,
        messages: [{ role: 'system', content: REQUIREMENT_SYSTEM_PROMPT }, { role: 'user', content: text.slice(0, 2000) }],
        temperature: 0,
        max_tokens: 260,
        stream: false,
      }),
      signal: controller.signal,
    });
    if (!response.ok) return fallback;
    const data = await response.json();
    const result = parseJsonObject(data?.choices?.[0]?.message?.content);
    const decision = result && (result.decision || result.requirement_decision);
    if (!['execute', 'clarify', 'not_applicable'].includes(decision)) return fallback;
    const rawQuestion = result.question || result.clarification_question || '';
    const question = typeof rawQuestion === 'string' ? rawQuestion.trim().slice(0, 160) : '';
    const missing = result.missing_dimension || result.missing || null;
    if (decision === 'clarify') {
      return { decision, question: question || '能再具体说说你想买什么、主要用来做什么吗？', missing_dimension: missing };
    }
    return { decision, question: null, missing_dimension: missing };
  } catch {
    return fallback;
  } finally {
    clearTimeout(timer);
  }
}
function resetDecisionState(session) {
  session.profile.category = null;
  session.profile.price_sensitivity = null;
  session.budget_max_cents = null;
  session.budget_min_cents = null;
  session.budget_around_cents = null;
  session.adjust_features = [];
  session.excluded_terms = [];
  session.required_brand = null;
  session.request_features = [];
  session.last_recommendations = [];
  session.pending_message = null;
  session.awaiting_selection = false;
  session.awaiting_cold_start = false;
  session.awaiting_requirement = false;
  session.requirement_message = null;
  session.candidates = [];
}
async function searchTurn(session, persona, { category, budget, budgetMin = null, features = [], excluded = [], requiredBrand = null, boost = false } = {}) {
  const recs = await buildRecs(session, persona, { category, budget, budgetMin, features, excluded, requiredBrand, boost });
  const goal = {
    category: session.profile.category || '', keyword: session.pending_message || '', search_query: session.pending_message || '',
    platform: 'ebay', currency: recs[0]?.currency || 'CNY', budget_max_cents: session.budget_max_cents ?? null, budget_min_cents: session.budget_min_cents ?? null,
    features: features.length ? features : (session.request_features || []),
  };
  return { recs, goal };
}
async function processChat(session, message) {
  let text = String(message || '').trim();
  let stage = 'idle', intent = 'open_ended', recs = [], quickReplies = null, persona = null, goal = null, answer = '';
  const finish = () => {
    const reply = makeReply(session, { answer, stage, intent, recs, quickReplies, persona, goal });
    session.turns.push({ turn_id: session.turns.length + 1, user: text, assistant: answer, created_at: new Date().toISOString() });
    return reply;
  };
  const resetMatch = text.match(/^(?:那|好的?|嗯|我)?\s*(重新来|重新开始|重来|重置|从头来|换个需求|换需求|清空条件)(?:一下|一次|吧|啊)?\s*[，,。.!！：:]?\s*(.*)$/);
  if (resetMatch) {
    let remainder = resetMatch[2].replace(/^[，,。.!！：:\s]+/, '').trim();
    if (/^(?:吧|啊|一下|一次)$/.test(remainder)) remainder = '';
    resetDecisionState(session);
    if (!remainder) {
      const role = session.active_persona_id ? PERSONA_BY_ID[session.active_persona_id] : null;
      answer = role ? `好，条件已经清空，当前角色还是「${role.name}」。直接告诉我新的需求吧。` : '好，条件已经清空。直接告诉我新的需求吧。';
      stage = 'persona_reset';
      persona = role;
      return finish();
    }
    text = remainder;
  }
  if (session.awaiting_requirement) {
    const base = session.requirement_message || session.pending_message || '';
    text = base ? `${base}\n补充需求：${text}` : text;
    session.pending_message = text;
    session.requirement_message = null;
    session.awaiting_requirement = false;
  }
  if (session.awaiting_cold_start) {
    const parsed = parseTagAnswers(text);
    applyTags(session.profile, parsed.tags);
    if (parsed.budget != null && session.budget_max_cents == null) session.budget_max_cents = parsed.budget;
    if (!session.profile.category) session.profile.category = detectCategory(session.pending_message || '') || detectCategory(text);
    if (session.budget_max_cents != null) session.profile.price_sensitivity = inferPriceSensitivity(session.budget_max_cents, session.profile.category);
    else if (/千元内|1-3千|3-5千|5千以上/.test(text)) session.profile.price_sensitivity = /千元内/.test(text) ? 'high' : /5千以上/.test(text) ? 'low' : 'medium';
    const presented = presentPersonas(session);
    answer = presented.answer; stage = presented.stage; quickReplies = presented.quickReplies;
    return finish();
  }
  if (session.awaiting_selection) {
    const picked = parsePersonaSelection(text, session.candidates);
    if (!picked) {
      answer = formatPersonaCards(session.candidates); stage = 'awaiting_persona_selection'; quickReplies = personaQuickReplies(session.candidates);
      return finish();
    }
    session.active_persona_id = picked;
    session.profile.selected_persona_id = picked;
    session.awaiting_selection = false;
    persona = PERSONA_BY_ID[picked];
    const baseMessage = session.pending_message || text;
    session.pending_message = baseMessage;
    applyText(session.profile, baseMessage);
    if (session.profile.category == null) session.profile.category = detectCategory(baseMessage);
    if (session.budget_max_cents == null) session.budget_max_cents = extractBudgetMax(baseMessage);
    if (session.budget_max_cents != null) session.profile.price_sensitivity = inferPriceSensitivity(session.budget_max_cents, session.profile.category);
    session.request_features = extractFeatures(baseMessage);
    const searched = await searchTurn(session, persona, { budget: session.budget_max_cents, budgetMin: session.budget_min_cents, features: session.request_features, boost: true });
    recs = searched.recs; goal = searched.goal;
    if (recs.length) {
      answer = (await llmPersonaReply({ persona, recs, message: baseMessage, mode: 'recommend', previousUser: session.turns.length ? session.turns[session.turns.length - 1].user : '' })) || naturalAnswer(persona, recs);
      session.last_recommendations = recs;
      stage = 'persona_recommended'; intent = 'product_recommend';
    } else {
      answer = `${OPENERS[persona.persona_id] || ''}暂时没有找到满足条件的商品，你可以放宽预算或换个说法再试。`;
      session.last_recommendations = [];
      stage = 'persona_no_result';
    }
    return finish();
  }
  if (session.active_persona_id) {
    persona = PERSONA_BY_ID[session.active_persona_id];
    const oldRecs = session.last_recommendations.slice();
    if (/换个博主|换一位博主|换个角色|换个人|换个达人|切换博主/.test(text)) {
      const presented = presentPersonas(session);
      answer = presented.answer; stage = presented.stage; quickReplies = presented.quickReplies; persona = null;
      return finish();
    }
    const targetPersona = text.length <= 20 && /切换|换成|换|用|让|要|请/.test(text)
      ? PERSONAS.find(p => text.includes(p.name) || text.toLowerCase().includes(p.persona_id)) : null;
    if (targetPersona) {
      session.active_persona_id = targetPersona.persona_id;
      session.profile.selected_persona_id = targetPersona.persona_id;
      persona = targetPersona;
      const searched = await searchTurn(session, targetPersona, {
        category: CATALOG_CATEGORY[session.profile.category] || canonicalCategory(session.profile.category),
        budget: session.budget_max_cents, budgetMin: session.budget_min_cents,
        features: session.request_features || session.adjust_features, excluded: session.excluded_terms, requiredBrand: session.required_brand, boost: true,
      });
      if (searched.recs.length) {
        session.last_recommendations = searched.recs;
        recs = searched.recs; goal = searched.goal;
        answer = (await llmPersonaReply({ persona: targetPersona, recs: searched.recs, message: text, mode: 'recommend', previousUser: session.turns.length ? session.turns[session.turns.length - 1].user : '' })) || naturalAnswer(targetPersona, searched.recs);
        stage = 'persona_recommended'; intent = 'product_recommend';
      } else if (oldRecs.length) {
        answer = (await llmPersonaReply({ persona: targetPersona, recs: oldRecs, message: text, mode: 'recommend' })) || naturalAnswer(targetPersona, oldRecs);
        stage = 'persona_recommended';
      } else {
        answer = `${OPENERS[targetPersona.persona_id] || ''}换我来帮你看看，暂时没筛到合适的商品，可以说说预算或品类。`;
        stage = 'persona_no_result';
      }
      return finish();
    }
    const adj = parseAdjustment(session, text);
    if (adj) {
      if (adj.reset) {
        session.adjust_features = []; session.excluded_terms = []; session.required_brand = null; session.request_features = [];
        session.budget_max_cents = null; session.budget_min_cents = null; session.budget_around_cents = null;
        session.profile.category = adj.category ? Object.keys(CATALOG_CATEGORY).find(k => CATALOG_CATEGORY[k] === adj.category) || session.profile.category : session.profile.category;
        session.last_recommendations = [];
      }
      if (adj.budgetAround != null) {
        session.budget_around_cents = adj.budgetAround;
        session.budget_min_cents = Math.round(adj.budgetAround * 0.7);
        session.budget_max_cents = Math.round(adj.budgetAround * 1.3);
      } else {
        session.budget_around_cents = null;
        if (adj.budget != null) {
          session.budget_max_cents = adj.budget;
          if (adj.budgetMin == null) session.budget_min_cents = null;
        }
        if (adj.budgetMin != null) {
          session.budget_min_cents = adj.budgetMin;
          if (adj.budget == null) session.budget_max_cents = null;
        }
      }
      for (const f of adj.features) {
        if (!session.adjust_features.includes(f)) session.adjust_features.push(f);
        if (!(session.request_features || []).includes(f)) (session.request_features = session.request_features || []).push(f);
      }
      if (adj.requiredBrand) {
        session.required_brand = adj.requiredBrand;
        session.excluded_terms = session.excluded_terms.filter(term => !recordMatches({ brand: adj.requiredBrand, title: adj.requiredBrand }, brandAliases(term)));
      }
      for (const term of adj.exclude) {
        if (!session.excluded_terms.includes(term)) session.excluded_terms.push(term);
        if (session.required_brand && recordMatches({ brand: session.required_brand, title: session.required_brand }, brandAliases(term))) session.required_brand = null;
      }
      if (adj.category) session.profile.category = Object.keys(CATALOG_CATEGORY).find(k => CATALOG_CATEGORY[k] === adj.category) || session.profile.category;
      if (adj.category) session.pending_message = text;
      if (adj.reset) {
        const requirement = await assessRequirement(text);
        if (requirement.decision === 'clarify') {
          session.requirement_message = text;
          session.awaiting_requirement = true;
          answer = requirement.question;
          stage = 'awaiting_requirement_clarification';
          return finish();
        }
      }
      const summary = adjustmentSummary(adj, session);
      const searched = await searchTurn(session, persona, {
        category: adj.category || CATALOG_CATEGORY[session.profile.category] || canonicalCategory(session.profile.category),
        budget: session.budget_max_cents, budgetMin: session.budget_min_cents, features: session.request_features || session.adjust_features,
        excluded: session.excluded_terms, requiredBrand: session.required_brand, boost: true,
      });
      if (!searched.recs.length) {
        session.last_recommendations = oldRecs;
        answer = adj.priceDown && oldRecs.length ? priceDownAnswer(persona, oldRecs)
          : oldRecs.length ? `${OPENERS[persona.persona_id] || ''}按你刚调的条件（${summary}）没筛到合适的，前面那几款先留着参考；可以把预算或条件放宽一点再试。`
          : `${OPENERS[persona.persona_id] || ''}按你刚调的条件（${summary}）没筛到合适的，可以把预算或条件放宽一点再试。`;
        recs = []; stage = 'persona_adjusted_no_match'; goal = searched.goal;
      } else {
        session.last_recommendations = searched.recs;
        recs = searched.recs; goal = searched.goal;
        answer = (await llmPersonaReply({ persona, recs: searched.recs, message: text, mode: 'adjustment', summary, oldRecs, previousUser: session.turns.length ? session.turns[session.turns.length - 1].user : '' }))
          || `按你刚调的条件（${summary}）重新筛了一遍。${naturalAnswer(persona, searched.recs)}`;
        stage = 'persona_adjusted'; intent = 'product_recommend';
      }
      return finish();
    }
    const follow = followupAnswer(persona, oldRecs, text);
    if (follow) {
      answer = (await llmPersonaReply({ persona, recs: oldRecs, message: text, mode: 'followup' })) || follow;
      stage = 'persona_followup'; recs = [];
      return finish();
    }
    // 新一轮需求或换品类
    applyText(session.profile, text);
    const newCategory = detectCategory(text);
    if (newCategory) {
      session.profile.category = newCategory;
      session.adjust_features = []; session.excluded_terms = []; session.required_brand = null;
      session.pending_message = text;
      const b = extractBudgetMax(text);
      session.budget_max_cents = b != null ? b : null;
      session.request_features = extractFeatures(text);
    } else if (/换成|改看|改买/.test(text)) {
      const c = canonicalCategory(text);
      if (c) {
        session.profile.category = Object.keys(CATALOG_CATEGORY).find(k => CATALOG_CATEGORY[k] === c) || session.profile.category;
        session.adjust_features = []; session.excluded_terms = []; session.required_brand = null;
        session.budget_max_cents = extractBudgetMax(text);
        session.pending_message = text; session.request_features = extractFeatures(text);
      }
    } else {
      const b = extractBudgetMax(text);
      if (b != null) session.budget_max_cents = b;
      const fs = extractFeatures(text);
      if (fs.length) session.request_features = fs;
      session.pending_message = text;
    }
    if (session.budget_max_cents != null) session.profile.price_sensitivity = inferPriceSensitivity(session.budget_max_cents, session.profile.category);
    const requirement = await assessRequirement(text);
    if (requirement.decision === 'clarify') {
      session.pending_message = text;
      session.requirement_message = text;
      session.awaiting_requirement = true;
      answer = requirement.question;
      stage = 'awaiting_requirement_clarification';
      return finish();
    }
    const searched = await searchTurn(session, persona, { budget: session.budget_max_cents, budgetMin: session.budget_min_cents, features: session.request_features, boost: true });
    if (!searched.recs.length) {
      answer = `${OPENERS[persona.persona_id] || ''}暂时没有找到满足条件的商品，你可以放宽预算或换个说法再试。`;
      stage = 'persona_no_result'; recs = []; goal = searched.goal;
    } else {
      session.last_recommendations = searched.recs;
      recs = searched.recs; goal = searched.goal;
      answer = (await llmPersonaReply({ persona, recs: searched.recs, message: text, mode: 'recommend', previousUser: session.turns.length ? session.turns[session.turns.length - 1].user : '' })) || naturalAnswer(persona, searched.recs);
      stage = 'persona_recommended'; intent = 'product_recommend';
    }
    return finish();
  }
  // 新会话
  session.pending_message = text;
  applyText(session.profile, text);
  if (!session.profile.category) session.profile.category = detectCategory(text);
  const initialAround = extractBudgetAround(text);
  if (initialAround != null) {
    session.budget_around_cents = initialAround;
    session.budget_min_cents = Math.round(initialAround * 0.7);
    session.budget_max_cents = Math.round(initialAround * 1.3);
  } else {
    session.budget_max_cents = extractBudgetMax(text);
  }
  if (session.budget_max_cents != null) session.profile.price_sensitivity = inferPriceSensitivity(session.budget_max_cents, session.profile.category);
  session.request_features = extractFeatures(text);
  const requirement = await assessRequirement(text);
  if (requirement.decision === 'clarify') {
    session.pending_message = text;
    session.requirement_message = text;
    session.awaiting_requirement = true;
    session.awaiting_cold_start = false;
    answer = requirement.question;
    stage = 'awaiting_requirement_clarification';
    return finish();
  }
  if (needsColdStart(session.profile, text) || !session.profile.category) {
    session.awaiting_cold_start = true;
    const reply = coldStartReply(session);
    answer = reply.answer; stage = reply.stage; quickReplies = reply.quickReplies;
  } else {
    const presented = presentPersonas(session);
    answer = presented.answer; stage = presented.stage; quickReplies = presented.quickReplies;
  }
  return finish();
}
function createSession() {
  return {
    session_id: hex(32), turns: [],
    profile: { tendency: {}, category: null, price_sensitivity: null, selected_persona_id: null, category_scores: {} },
    active_persona_id: null, awaiting_selection: false, awaiting_cold_start: false, awaiting_requirement: false, requirement_message: null, candidates: [], pending_message: null,
    adjust_features: [], excluded_terms: [], required_brand: null, budget_max_cents: null, budget_min_cents: null, budget_around_cents: null, request_features: [],
    last_recommendations: [],
  };
}
function getSession(id) {
  if (!id) return null;
  return sessions.get(String(id)) || null;
}
function createJob(message, sessionId, requestId) {
  let session = getSession(sessionId);
  if (!session) {
    session = createSession();
    sessions.set(session.session_id, session);
  }
  const job = { job_id: hex(32), session_id: session.session_id, status: 'running', stage: 'running' };
  jobs.set(job.job_id, job);
  const completion = processChat(session, message).then(result => {
    job.status = 'complete';
    job.stage = 'complete';
    job.result = result;
    return result;
  }).catch(error => {
    console.error('[job] failed', error && error.message ? error.message : error);
    job.status = 'failed';
    job.stage = 'failed';
    job.error = { code: 'INTERNAL_ERROR', message: 'server error' };
    return null;
  });
  return { job, completion };
}

const MIME = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png', '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.ico': 'image/x-icon', '.woff': 'font/woff', '.woff2': 'font/woff2',
};
function sendJson(res, status, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': Buffer.byteLength(body), 'Cache-Control': 'no-store' });
  res.end(body);
}
function readBody(req) {
  return new Promise((resolve, reject) => {
    let raw = '';
    req.on('data', chunk => { raw += chunk; if (raw.length > 2_000_000) reject(new Error('payload too large')); });
    req.on('end', () => {
      if (!raw) return resolve({});
      try { resolve(JSON.parse(raw)); } catch { reject(new Error('invalid json')); }
    });
    req.on('error', reject);
  });
}
function serveStatic(req, res, pathname) {
  let relative = decodeURIComponent(pathname).replace(/^\/+/, '');
  if (!relative || relative.endsWith('/')) relative += 'index.html';
  const filePath = path.resolve(WEB_ROOT, relative);
  if (!filePath.startsWith(path.resolve(WEB_ROOT) + path.sep) && filePath !== path.resolve(WEB_ROOT)) {
    res.writeHead(403); res.end('Forbidden'); return;
  }
  let target = filePath;
  if (!fs.existsSync(target) || !fs.statSync(target).isFile()) {
    if (path.extname(relative)) { res.writeHead(404); res.end('Not found'); return; }
    target = path.join(WEB_ROOT, 'index.html');
  }
  const ext = path.extname(target).toLowerCase();
  const headers = { 'Content-Type': MIME[ext] || 'application/octet-stream' };
  if (ext === '.html') headers['Cache-Control'] = 'no-store';
  else if (target.includes(`${path.sep}assets${path.sep}`)) headers['Cache-Control'] = 'public, max-age=31536000, immutable';
  fs.createReadStream(target).on('error', () => { res.writeHead(500); res.end('Internal error'); }).pipe(res.writeHead(200, headers));
}
const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url, 'http://localhost');
    let pathname = url.pathname;
    if (pathname === '/api' || pathname.startsWith('/api/')) pathname = pathname.slice(4) || '/';
    if (req.method === 'OPTIONS') { res.writeHead(204, { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': '*', 'Access-Control-Allow-Methods': 'GET,POST,DELETE,OPTIONS' }); res.end(); return; }
    if (pathname === '/health') return sendJson(res, 200, { status: 'ok', service: 'evipick-agent' });
    if (pathname === '/ready') return sendJson(res, 200, { status: 'ready', data_source: DATA_SOURCE });
    if (pathname === '/v1/me') return sendJson(res, 200, { user_id: null, authenticated: false });
    if (pathname === '/v1/notifications' && req.method === 'GET') return sendJson(res, 200, { notifications: [] });
    if (/^\/v1\/notifications\/[^/]+\/read$/.test(pathname) && req.method === 'POST') return sendJson(res, 200, { ok: true });
    if (pathname === '/v1/memories' && req.method === 'GET') return sendJson(res, 200, { memories: [] });
    if (/^\/v1\/memories\/[^/]+$/.test(pathname) && req.method === 'DELETE') return sendJson(res, 200, { ok: true });
    if (pathname === '/v1/monitors' && req.method === 'GET') return sendJson(res, 200, { monitors: [] });
    if (/^\/v1\/monitors\/[^/]+$/.test(pathname) && req.method === 'DELETE') return sendJson(res, 200, { ok: true });
    if (/^\/v1\/prices\/[^/]+\/history$/.test(pathname) && req.method === 'GET') return sendJson(res, 200, { sku_id: decodeURIComponent(pathname.split('/')[3]), currency: 'CNY', points: [], summary: { history_quality: 'mock' } });
    if (pathname === '/v1/chat/jobs' && req.method === 'POST') {
      const body = await readBody(req);
      const { job } = createJob(String(body.message || ''), body.session_id, body.request_id);
      return sendJson(res, 200, job);
    }
    if (pathname.startsWith('/v1/jobs/') && req.method === 'GET') {
      const job = jobs.get(pathname.split('/').pop());
      if (!job) return sendJson(res, 404, { error: { code: 'JOB_NOT_FOUND', message: 'job not found' } });
      return sendJson(res, 200, job);
    }
    if (pathname === '/v1/chat' && req.method === 'POST') {
      const body = await readBody(req);
      const { completion } = createJob(String(body.message || ''), body.session_id, body.request_id);
      const result = await completion;
      if (!result) return sendJson(res, 500, { error: { code: 'INTERNAL_ERROR', message: 'server error' } });
      return sendJson(res, 200, result);
    }
    const sessionMatch = pathname.match(/^\/v1\/sessions\/([^/]+)$/);
    if (sessionMatch) {
      const session = getSession(sessionMatch[1]);
      if (!session) return sendJson(res, 404, { error: { code: 'SESSION_NOT_FOUND', message: 'session not found' } });
      if (req.method === 'DELETE') { sessions.delete(session.session_id); return sendJson(res, 200, { ok: true }); }
      if (req.method === 'GET') {
        return sendJson(res, 200, {
          session_id: session.session_id,
          turns: session.turns.map(t => ({ turn_id: t.turn_id, user: t.user, assistant: t.assistant, created_at: t.created_at })),
          context: { phase: 'idle', last_recommendations: session.last_recommendations, zhihu_models: [], platform: 'ebay' },
        });
      }
    }
    if (pathname.startsWith('/v1/')) return sendJson(res, 404, { error: { code: 'NOT_FOUND', message: 'not found' } });
    if (req.method !== 'GET' && req.method !== 'HEAD') { res.writeHead(405); res.end('Method not allowed'); return; }
    serveStatic(req, res, pathname);
  } catch (error) {
    sendJson(res, 500, { error: { code: 'INTERNAL_ERROR', message: 'server error' } });
  }
});
server.listen(PORT, '0.0.0.0', () => {
  console.log(`EviPick demo server listening on 0.0.0.0:${PORT}`);
});
