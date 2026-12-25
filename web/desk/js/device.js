/* 设备判定：与移动端原型同一套规则，结果写 html[data-device]。 */

export function detectDevice() {
  const ua = navigator.userAgent || '';
  const uaData = navigator.userAgentData || null;
  const platform = uaData && uaData.platform ? String(uaData.platform) : '';
  const uaMobile = uaData && typeof uaData.mobile === 'boolean' ? uaData.mobile : null;
  const touchPoints = typeof navigator.maxTouchPoints === 'number' ? navigator.maxTouchPoints : 0;
  const isAndroid = /Android/i.test(ua) || /Android/i.test(platform);
  let device = 'desktop';
  let rule = '未命中移动/平板特征 → desktop';
  if (/iPhone|iPod/i.test(ua)) {
    device = 'phone';
    rule = 'UA 含 iPhone/iPod → phone';
  } else if (/iPad/i.test(ua)) {
    device = 'tablet';
    rule = 'UA 含 iPad → tablet';
  } else if (isAndroid) {
    if (/Tablet/i.test(ua) || !/Mobile/i.test(ua)) {
      device = 'tablet';
      rule = /Tablet/i.test(ua) ? 'Android 且 UA 含 Tablet → tablet' : 'Android 且 UA 无 "Mobile" → tablet';
    } else {
      device = 'phone';
      rule = 'Android 且 UA 含 "Mobile" → phone';
    }
  } else if (/Tablet/i.test(ua)) {
    device = 'tablet';
    rule = 'UA 含 Tablet → tablet';
  } else if (/Macintosh/i.test(ua) && touchPoints > 1) {
    device = 'tablet';
    rule = 'Macintosh UA + maxTouchPoints=' + touchPoints + ' (>1，iPadOS 桌面模式) → tablet';
  }
  return { device, rule, ua, platform, uaMobile, touchPoints };
}

export function applyDevice() {
  const info = detectDevice();
  document.documentElement.dataset.device = info.device;
  console.log('[EpsilonDesk] device=' + info.device + ' (' + info.rule + ') | UA=' + info.ua);
  return info;
}
