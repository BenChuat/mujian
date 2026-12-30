// Mujian activity explorer. Only the active map sheet is fetched. All assets are local.
const sheets = new Map([
  ['北京','beijing'],['天津','tianjin'],['河北','hebei'],['山西','shanxi'],['内蒙古','neimenggu'],
  ['辽宁','liaoning'],['吉林','jilin'],['黑龙江','heilongjiang'],['上海','shanghai'],['江苏','jiangsu'],
  ['浙江','zhejiang'],['安徽','anhui'],['福建','fujian'],['江西','jiangxi'],['山东','shandong'],
  ['河南','henan'],['湖北','hubei'],['湖南','hunan'],['广东','guangdong'],['广西','guangxi'],
  ['海南','hainan'],['重庆','chongqing'],['四川','sichuan'],['贵州','guizhou'],['云南','yunnan'],
  ['西藏','xizang'],['陕西','shanxi1'],['甘肃','gansu'],['青海','qinghai'],['宁夏','ningxia'],
  ['新疆','xinjiang'],['台湾','taiwan'],['香港','xianggang'],['澳门','aomen']
]);
const names = locale => typeof Intl.DisplayNames === 'function' ? new Intl.DisplayNames(locale, {type:'region'}) : null;
const zh = names('zh-Hans');
const en = names('en');
// ECharts 4.9 world geometry uses short labels for a number of territories.
const exceptions = new Map(Object.entries({
  CN:'China', US:'United States', GB:'United Kingdom', EH:'W. Sahara', TF:'Fr. S. Antarctic Lands',
  AG:'Antigua and Barb.', BA:'Bosnia and Herz.', CF:'Central African Rep.', CD:'Dem. Rep. Congo',
  CG:'Congo', KY:'Cayman Is.', CZ:'Czech Rep.', DO:'Dominican Rep.', FK:'Falkland Is.', FO:'Faeroe Is.',
  GQ:'Eq. Guinea', HM:'Heard I. and McDonald Is.', IO:'Br. Indian Ocean Ter.', MP:'N. Mariana Is.',
  KP:'Dem. Rep. Korea', PF:'Fr. Polynesia', SS:'S. Sudan', GS:'S. Geo. and S. Sandw. Is.',
  SB:'Solomon Is.', PM:'St. Pierre and Miquelon', TC:'Turks and Caicos Is.', VC:'St. Vin. and Gren.',
  VI:'U.S. Virgin Is.', KR:'Korea', TR:'Turkey', RU:'Russia', TW:'Taiwan', SZ:'Swaziland',
  CI:"Côte d'Ivoire", MM:'Myanmar', MK:'Macedonia'
}));
const stripRegion = name => String(name).replace(/(特别行政区|维吾尔自治区|回族自治区|壮族自治区|自治区|省|市)$/, '');
const format = value => Number(value || 0).toLocaleString('zh-CN');
const count = row => Math.max(0, Number(row.value) || 0);

async function engine() {
  if (!window.echarts) {
    await new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = '/static/vendor/echarts.min.js';
      script.addEventListener('load', resolve, {once:true});
      script.addEventListener('error', () => { script.remove(); reject(new Error('地图组件未载入')); }, {once:true});
      document.head.append(script);
    });
  }
  return window.echarts;
}

function dataset(activity, level, logins) {
  const field = logins ? 'login_geo' : 'geo';
  const key = level === 'world' ? field : level === 'china' ? field + '_provinces' : field + '_cities';
  const combined = new Map();
  for (const row of activity[key] || []) {
    if (!row.name || !count(row)) continue;
    let name = row.name;
    let label = name;
    if (level === 'world' && /^[A-Z]{2}$/.test(name)) {
      label = zh?.of(name) || name;
      name = exceptions.get(name) || en?.of(name) || name;
    } else if (level === 'china') {
      label = name = stripRegion(name);
    } else if (sheets.has(level) && stripRegion(row.province) !== level) {
      continue;
    }
    const prev = combined.get(name);
    combined.set(name, {name, label, value:(prev?.value || 0) + count(row)});
  }
  return [...combined.values()].sort((a,b) => b.value - a.value || a.label.localeCompare(b.label, 'zh'));
}

export function createActivityMap(section) {
  const find = selector => section.querySelector(selector);
  const canvas = find('[data-chart="map"]');
  const status = find('[data-map-status]');
  const metric = find('#ov-map-source');
  const region = find('#ov-map-level');
  const touch = find('[data-map-touch]');
  const ranked = find('[data-ranking]');
  const title = find('[data-region-heading]');
  const smallScreen = window.matchMedia('(pointer:coarse),(max-width:700px)');
  const group = find('[data-provinces]');
  group.replaceChildren(...Array.from(sheets.keys(), name => new Option(name, name)));
  let chart, snapshot, initializing, change = 0, lastLevel, first = true;
  const select = where => {
    if (!where || where === region.value) return;
    region.value = where;
    paint();
  };
  function next(name) {
    if (region.value === 'world' && name === 'China') return 'china';
    if (region.value === 'china' && sheets.has(name)) return name;
    return '';
  }
  function rank(rows, logins) {
    const scope = region.value === 'world' ? '国家 / 地区' : region.value === 'china' ? '省级地区' : region.value;
    const unit = logins ? '次' : '人';
    title.textContent = scope + ' · ' + (logins ? '登录次数' : '活跃用户');
    canvas.setAttribute('aria-label', title.textContent + '，详细统计见地区列表');
    const top = rows[0]?.value || 1;
    ranked.replaceChildren(...rows.map(row => {
      const item = document.createElement('li');
      const target = next(row.name);
      const link = document.createElement(target ? 'button' : 'span');
      link.textContent = row.label;
      if (target) {
        link.type = 'button';
        link.setAttribute('aria-label','查看' + row.label + '地图');
        link.addEventListener('click', () => select(target));
      }
      const value = document.createElement('strong');
      value.textContent = format(row.value) + ' ' + unit;
      item.append(link,value);
      item.style.setProperty('--share', Math.min(100, 100 * row.value / top) + '%');
      return item;
    }));
    find('[data-region-empty]').textContent = rows.length ? '' : '暂无可定位的数据';
    const suffix = logins ? 'logins' : 'users';
    const excluded = snapshot['unlocated_' + suffix] || 0;
    const local = snapshot['internal_' + suffix] || 0;
    find('[data-excluded]').textContent = excluded ?
      '未定位 ' + format(excluded) + ' ' + unit + '，其中内网 ' + format(local) + ' ' + unit : '';
  }
  async function paint() {
    if (!snapshot) return;
    const revision = ++change;
    const level = region.value;
    const logins = metric.value === 'login';
    const rows = dataset(snapshot,level,logins);
    rank(rows, logins);
    if (lastLevel !== level) {
      status.textContent = '载入地图中…';
      status.hidden = false;
    }
    try {
      const lib = await (initializing ||= engine());
      if (revision !== change) return;
      if (!lib.getMap(level)) {
        const stem = sheets.has(level) ? 'province/' + sheets.get(level) : level;
        const response = await fetch('/static/maps/' + stem + '.json', {credentials:'same-origin'});
        if (!response.ok) throw Error('地图文件缺失');
        const geometry = await response.json();
        if (revision !== change) return;
        lib.registerMap(level, geometry);
      }
      if (!chart) {
        chart = lib.init(canvas, null, {renderer:'canvas',devicePixelRatio:Math.min(2,devicePixelRatio)});
        chart.on('click', event => select(next(event.name)));
        const watch = new ResizeObserver(() => chart.resize());
        watch.observe(canvas);
      }
      const colors = getComputedStyle(section);
      const color = key => colors.getPropertyValue('--heat-' + key).trim();
      const max = Math.max(1, rows[0]?.value || 0);
      const tooltipNames = new Map(rows.map(r => [r.name, r.label]));
      const settings = {
        animation:!matchMedia('(prefers-reduced-motion: reduce)').matches,
        animationDuration:230, animationDurationUpdate:160,
        tooltip:{trigger:'item',confine:true,renderMode:'richText',
          formatter: point => (tooltipNames.get(point.name) || point.name) + '   ' +
            format(point.value) + (logins ? ' 次' : ' 人')},
        visualMap:{show:false,min:0,max,inRange:{color:['low','mid','high'].map(color)}},
        series:[{
          type:'map',map:level,roam:true,scaleLimit:{min:.8,max:6},selectedMode:false,
          itemStyle:{areaColor:'#e1e9df',borderColor:'#fffefa',borderWidth:1},
          emphasis:{label:{show:false},itemStyle:{areaColor:'#d1de8e'}},data:rows.map(({name,value}) => ({name,value}))
        }]
      };
      chart.setOption(settings,{notMerge:lastLevel !== level});
      lastLevel = level;
      status.hidden = true;
    } catch (_) {
      if (revision !== change) return;
      initializing = null;
      status.textContent = '地图暂不可用，仍可查看地区列表。点击刷新重试。';
      status.hidden = false;
    }
  }
  function toggle(enabled) {
    find('.ov-map-box').classList.toggle('is-interactive', enabled);
    touch.setAttribute('aria-pressed', String(enabled));
    touch.textContent = enabled ? '恢复滚动' : '操作地图';
    if (!enabled) chart?.dispatchAction({type:'hideTip'});
  }
  touch.addEventListener('click', () => toggle(touch.getAttribute('aria-pressed') !== 'true'));
  smallScreen.addEventListener?.('change', () => toggle(false));
  region.addEventListener('change', paint);
  metric.addEventListener('change', () => { first = false; paint(); });
  return data => {
    snapshot = data;
    if (first && !data.geo?.length && data.login_geo?.length) metric.value = 'login';
    first = false;
    paint();
  };
}
