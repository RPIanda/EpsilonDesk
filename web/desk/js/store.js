/* ============================================================================
   edesk v2 · store.js — IndexedDB 键值仓（桌面壳 P1：窗口布局持久化）。

   只存非敏感的布局数据（窗口位置/尺寸/开合）。凭据红线不动：CSRF 只活在
   api.js 模块内存里，任何 storage 都不写。

   降级路径：indexedDB 不可用/抛错（隐私模式、部分 WebView）→ 内存 Map
   兜底，本次会话内读写照常，刷新即失——恢复逻辑对「没有上次」本就免疫。
   -------------------------------------------------------------------------- */

const DB_NAME = 'edesk';
const STORE_NAME = 'state';

const mem = new Map();
let broken = false;      // 一旦 IDB 报错，本次会话不再尝试
let dbPromise = null;

function openDb() {
  if (dbPromise) return dbPromise;
  dbPromise = new Promise((resolve, reject) => {
    if (!('indexedDB' in window)) { reject(new Error('no indexedDB')); return; }
    let req;
    try {
      req = indexedDB.open(DB_NAME, 1);
    } catch (err) {
      reject(err);
      return;
    }
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) db.createObjectStore(STORE_NAME);
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error || new Error('idb open failed'));
    req.onblocked = () => reject(new Error('idb blocked'));
  });
  return dbPromise;
}

function withStore(mode, run) {
  return openDb().then((db) => new Promise((resolve, reject) => {
    const tx = db.transaction(STORE_NAME, mode);
    const req = run(tx.objectStore(STORE_NAME));
    tx.oncomplete = () => resolve(req.result);
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error || new Error('tx aborted'));
  }));
}

export async function getItem(key) {
  if (!broken) {
    try {
      const val = await withStore('readonly', (s) => s.get(key));
      if (val !== undefined) return val;
    } catch (err) {
      broken = true;
      console.warn('[store] IndexedDB unavailable, degraded to memory:', err);
    }
  }
  return mem.has(key) ? mem.get(key) : null;
}

export async function setItem(key, value) {
  mem.set(key, value);   // 内存永远先写：落盘失败本次会话仍可用
  if (broken) return;
  try {
    await withStore('readwrite', (s) => s.put(value, key));
  } catch (err) {
    broken = true;
    console.warn('[store] persist degraded to memory:', err);
  }
}
