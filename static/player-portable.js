// Only the Windows host's own display/presenter pages load these controls.
export function portableControls({api, dialog, textNode, button, notify, issueInvite, loadQR}) {
  function inviteHelp(body, url, showingPIN = false) {
    const help = textNode('div', '', 'lanInviteHelp');
    if (url && !showingPIN) {
      help.append(textNode('span', '也可在手机浏览器输入'),
        textNode('code', new URL(url).origin));
    }
    help.append(button('连不上？换用热点', network, 'linkButton'));
    body.append(help);
    // Refresh the invitation if the laptop moves to another network while it is on screen.
    async function checkAddress() {
      if (!help.isConnected) return;
      if (!document.hidden) {
        try {
          const info = await api('/api/portable/network');
          const previous = url ? new URL(url).hostname : '';
          if (help.isConnected && info.address !== previous && (info.address || previous)) {
            await issueInvite();
            return;
          }
        } catch {
          // Keep the short address visible through a momentary interface change.
        }
      }
      if (help.isConnected) setTimeout(checkAddress, 3500);
    }
    setTimeout(checkAddress, 3500);
  }

  async function network() {
    const body = dialog('network', '局域网与热点');
    const section = textNode('div', '', 'lanSetup');
    body.append(section);
    const hint = () => textNode('p', '也可在手机系统设置里开启个人热点，让电脑加入，再显示场次码。', 'fine');
    function recovery(error) {
      if (!section.isConnected) return;
      section.replaceChildren(textNode('p', error.message || '暂时无法读取网络信息。'), hint(),
        button('重新检查网络', network), button('显示场次码', issueInvite, 'primary'));
    }
    function render(info) {
      if (!section.isConnected) return;
      section.replaceChildren();
      if (info.addresses.length > 1) {
        const label = textNode('label', '手机可访问的电脑地址', 'lanAddress');
        const select = document.createElement('select');
        for (const address of info.addresses) select.add(new Option(address, address));
        select.value = info.address;
        select.onchange = async () => {
          select.disabled = true;
          try {
            await api('/api/portable/network', {address:select.value});
            if (section.isConnected) await issueInvite();
          } catch (err) { recovery(err); }
        };
        label.append(select);
        section.append(label);
      } else {
        section.append(textNode('p', info.address ? '电脑当前地址 ' + info.address : '尚未找到可供手机连接的局域网地址。'));
      }
      if (info.hotspot === 'on' && info.ssid && info.password) {
        section.append(textNode('p', '先用手机系统相机扫下方 Wi-Fi 码，确认加入后，再打开场次码。'));
        const canvas = document.createElement('canvas');
        canvas.className = 'qr';
        canvas.setAttribute('aria-label', '加入放映热点的 Wi-Fi 二维码');
        const field = value => value.replace(/[\\;,":]/g, ch => '\\' + ch);
        const payload = 'WIFI:T:WPA;S:' + field(info.ssid) + ';P:' + field(info.password) + ';;';
        loadQR().then(lib => lib.toCanvas(canvas, payload, {width:192, margin:3}))
          .catch(() => { canvas.hidden = true; });
        const details = textNode('dl', '', 'hotspotDetails');
        details.append(textNode('dt','网络名称'),textNode('dd',info.ssid),
          textNode('dt','密码'),textNode('dd',info.password));
        section.append(canvas, details);
        if (info.message) section.append(textNode('p', info.message, 'fine'));
        section.append(button('手机已加入，显示场次码', issueInvite, 'primary'));
        return;
      }
      const hotspotButton = button('创建放映热点', async () => {
        hotspotButton.disabled = true;
        hotspotButton.textContent = '正在创建热点…';
        try { render(await api('/api/portable/hotspot', {})); }
        catch (err) { recovery(err); }
      });
      if (info.hotspot !== 'unavailable') section.append(hotspotButton);
      if (info.message) section.append(textNode('p', info.message, 'fine'));
      section.append(hint(), button('显示场次码', issueInvite, 'primary'));
    }
    section.append(textNode('p','正在读取电脑的网络地址…'));
    try { render(await api('/api/portable/network')); }
    catch (err) { recovery(err); }
  }

  function finished(body, discarded) {
    if (!discarded) {
      const link = textNode('a', '下载本场记录');
      link.href = '/api/portable/record';
      link.download = '';
      body.append(textNode('p', '把记录文件带回联网设备，在幕间文件库中选择「导入离线记录」。'), link);
    }
    const restart = button('再放映一次', async () => {
      restart.disabled = true;
      try {
        const result = await api('/api/portable/rooms', {});
        if (!/^\/show\/[A-Za-z0-9_-]+$/.test(result.display_url)) throw Error('无法打开新场次。');
        location.assign(result.display_url);
      } catch (err) { restart.disabled = false; notify(err.message); }
    });
    body.append(restart);
  }
  return {inviteHelp, network, finished};
}
