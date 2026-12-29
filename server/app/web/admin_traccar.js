(() => {
  const COMMON_SETTINGS = {
    accuracy: 'high',
    distance: '0',
    interval: '5',
    heartbeat: '0',
    buffer: 'true',
    stop_detection: 'false',
  };

  function buildTraccarUri(platform) {
    const participantId = document.getElementById('credGpsUser')?.value.trim() || '';
    const secret = document.getElementById('credGpsPassword')?.value || '';
    const ownTracksUrl = document.getElementById('credGpsUrl')?.value.trim() || '';
    if (!participantId || !secret || !ownTracksUrl) return '';

    const traccarUrl = ownTracksUrl.endsWith('/owntracks')
      ? ownTracksUrl.slice(0, -'/owntracks'.length) + '/traccar'
      : `${window.location.origin}/api/v1/gps/traccar`;
    const settings = {
      url: traccarUrl,
      id: `${participantId}.${secret}`,
      ...COMMON_SETTINGS,
    };
    if (platform === 'android') {
      settings.wakelock = 'true';
      settings.prefer_platform_providers = 'false';
    }
    return `org.traccar.client://config?${new URLSearchParams(settings).toString()}`;
  }

  async function copyUri(input) {
    const value = input.value;
    if (!value) {
      toast('请先生成 GPS 密码');
      return;
    }
    try {
      await navigator.clipboard.writeText(value);
      toast('Traccar 配置链接已复制');
    } catch {
      window.prompt('请复制 Traccar 配置链接：', value);
    }
  }

  function createPlatformRow(platform, label) {
    const wrapper = document.createElement('div');
    wrapper.style.marginTop = '10px';

    const heading = document.createElement('div');
    heading.style.fontWeight = '600';
    heading.style.marginBottom = '6px';
    heading.textContent = label;
    wrapper.appendChild(heading);

    const row = document.createElement('div');
    row.className = 'row';

    const input = document.createElement('input');
    input.className = 'mono';
    input.readOnly = true;
    input.style.flex = '1';
    input.id = platform === 'android' ? 'traccarAndroidUri' : 'traccarIosUri';
    row.appendChild(input);

    const copy = document.createElement('button');
    copy.type = 'button';
    copy.className = 'btn small';
    copy.textContent = '复制链接';
    copy.addEventListener('click', () => { void copyUri(input); });
    row.appendChild(copy);

    const launch = document.createElement('a');
    launch.className = 'btn small';
    launch.id = platform === 'android' ? 'traccarAndroidLaunch' : 'traccarIosLaunch';
    launch.textContent = '本机打开';
    launch.href = '#';
    launch.addEventListener('click', event => {
      const uri = buildTraccarUri(platform);
      if (!uri) {
        event.preventDefault();
        toast('请先生成 GPS 密码');
        return;
      }
      launch.href = uri;
    });
    row.appendChild(launch);

    wrapper.appendChild(row);
    return wrapper;
  }

  function refreshTraccarLinks() {
    const pairs = [
      ['android', 'traccarAndroidUri', 'traccarAndroidLaunch'],
      ['ios', 'traccarIosUri', 'traccarIosLaunch'],
    ];
    for (const [platform, inputId, launchId] of pairs) {
      const input = document.getElementById(inputId);
      const launch = document.getElementById(launchId);
      if (!input || !launch) continue;
      const uri = buildTraccarUri(platform);
      input.value = uri;
      launch.href = uri || '#';
      launch.setAttribute('aria-disabled', String(!uri));
    }
  }

  function mountTraccarAdminGuide() {
    const dialog = document.getElementById('onboardingDialog');
    if (!dialog || document.getElementById('traccarAdminGuide')) return;

    const ownTracksGuide = dialog.querySelector('.owntracks-guide');
    if (!ownTracksGuide) return;

    const gpsHeading = dialog.querySelector('.credential-sections section:first-child strong');
    if (gpsHeading?.textContent.trim() === 'GPS / OwnTracks') {
      gpsHeading.textContent = 'GPS / OwnTracks / Traccar';
    }

    const guide = document.createElement('div');
    guide.className = 'owntracks-guide';
    guide.id = 'traccarAdminGuide';

    const title = document.createElement('strong');
    title.textContent = 'Traccar 双平台配置';
    guide.appendChild(title);

    guide.appendChild(createPlatformRow('ios', 'iOS 配置链接'));
    guide.appendChild(createPlatformRow('android', 'Android 配置链接'));

    const settings = document.createElement('details');
    settings.className = 'field-notes';
    settings.innerHTML = `<summary>配置说明</summary>
      <p>在装有 Traccar Client 的手机上打开链接。两端与 OwnTracks 共用当前被试的 GPS 密码。</p>
      <p>均使用高精度、距离 0、离线缓存并关闭停止检测。iOS 由系统调度，间隔可能超过 5 秒。Android 请求间隔 5 秒，启用 Wake lock。</p>`;
    guide.appendChild(settings);

    ownTracksGuide.insertAdjacentElement('afterend', guide);
    refreshTraccarLinks();
  }

  mountTraccarAdminGuide();

  document.getElementById('onboardingDialog').addEventListener('credentials-updated', () => {
    mountTraccarAdminGuide();
    refreshTraccarLinks();
  });
})();
