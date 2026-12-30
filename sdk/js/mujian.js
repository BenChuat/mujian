/*! Mujian launch button v1 by benchuat · https://ppt.benchuat.cn:9696/
 * Non-commercial use only under the included LICENSE and NOTICE.
 * Publish corresponding source and attribution when sharing or hosting changes.
 * Only the host backend holds the API key.
 */
(() => {
  'use strict';
  async function present({source, data={}, headers={}, target="window", origin, timeout=45000, pending="正在准备放映…"}) {
    const endpoint=new URL(source, location.origin);
    if (endpoint.origin!==location.origin) throw Error("需要本站的放映接口");
    let tab;
    if (target==="window") {
      tab=window.open("about:blank","_blank");
      if (!tab) throw Error("浏览器阻止了新窗口，请允许弹窗后重试，或使用本地演示。");
      tab.opener=null;
      tab.document.title=pending;
      const msg=tab.document.createElement('p');
      msg.textContent=pending;
      msg.style="font:500 17px system-ui;color:#205a46";
      tab.document.body.style="margin:0;display:grid;place-items:center;background:#f7f6f2;height:100vh";
      tab.document.body.append(msg);
    }
    const controller=new AbortController();
    const deadline=setTimeout(()=>controller.abort(),timeout);
    try {
      const response=await fetch(endpoint,{method:"POST",credentials:"same-origin",cache:"no-store",
        signal:controller.signal,headers:{"Content-Type":"application/json",...headers},body:JSON.stringify(data)});
      const result=await response.json().catch(()=>null);
      if (!response.ok || !result?.url) throw Error(typeof result?.detail==='string'?result.detail:'放映请求未完成，请重新登录或稍后再试。');
      const url=new URL(result.url);
      if (url.origin!==new URL(origin).origin || url.pathname!=="/connect/open" ||
          !/^#[\w-]{43}$/.test(url.hash) || url.username || url.password) throw Error("无效的幕间启动地址");
      if (tab?.closed) throw Error('放映窗口已关闭');
      if (tab) tab.location.replace(url.href); else location.assign(url.href);
    } catch(error) {
      if (tab && !tab.closed) tab.close();
      if (error.name==="AbortError") throw Error("放映准备超时，请稍后重试或使用本地演示。");
      throw error;
    } finally { clearTimeout(deadline); }
  }
  window.Mujian=Object.freeze({present});
})();
