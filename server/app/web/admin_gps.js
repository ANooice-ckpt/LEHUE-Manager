let gpsTrackMap = null, gpsTrackLayers = null, gpsTrackTile = null, gpsTrackHours = 12;
let gpsTrackRequest = 0;

function clearGpsTrack(){
  for(const id of ['trackLatest','trackCount','trackGap','trackPoor','gpsTrackWindow']) $(id).textContent='—';
  gpsTrackLayers?.clearLayers();
  // The old map centre alone can reveal the previous person's whereabouts.
  $('gpsTrackMap').hidden=true;
  gpsTrackMap?.remove?.();
  gpsTrackMap=gpsTrackLayers=gpsTrackTile=null;
}
$('gpsTrackDialog').addEventListener('close',()=>{
  if ($('gpsTrackDialog').open) return;
  ++gpsTrackRequest;
  selectedTrackSubject='';
  clearGpsTrack();
});

function formatGap(seconds){if(seconds===null||seconds===undefined)return '—';return seconds>=60?`${(seconds/60).toFixed(1)} min`:`${Number(seconds).toFixed(0)} s`}
function ensureGpsMap(config){
  if(!gpsTrackMap){gpsTrackMap=L.map('gpsTrackMap',{preferCanvas:true});gpsTrackLayers=L.layerGroup().addTo(gpsTrackMap)}
  if(!gpsTrackTile)gpsTrackTile=L.tileLayer(config.tile_url,{attribution:config.attribution,maxZoom:19}).addTo(gpsTrackMap);
}
async function openGpsTrack(pid){selectedTrackSubject=pid;gpsTrackHours=12;$('gpsTrackTitle').textContent=`被试 ${pid} · GPS 轨迹`;if(!$('gpsTrackDialog').open)$('gpsTrackDialog').showModal();await loadGpsTrack(gpsTrackHours)}
async function loadGpsTrack(hours){
  if(!selectedTrackSubject)return;gpsTrackHours=Number(hours);document.querySelectorAll('[data-track-hours]').forEach(b=>b.classList.toggle('active',Number(b.dataset.trackHours)===gpsTrackHours));
  const subject=selectedTrackSubject, range=gpsTrackHours, request=++gpsTrackRequest;
  const current=()=>request===gpsTrackRequest && $('gpsTrackDialog').open;
  clearGpsTrack();
  $('gpsTrackMessage').className='muted track-message';$('gpsTrackMessage').textContent='正在读取轨迹…';
  try{
    const data=await api(`/api/v1/web/subjects/${encodeURIComponent(subject)}/gps-track?hours=${range}`);
    if(!current())return;
    if(data.participant_id!==subject||data.window_hours!==range)throw new Error('轨迹归属或时间窗不符，请重新读取。');
    $('trackLatest').textContent=fmtTime(data.latest_recorded_at_utc);$('trackCount').textContent=String(data.total_point_count);$('trackGap').textContent=formatGap(data.max_gap_seconds);$('trackPoor').textContent=data.poor_accuracy_percentage===null?'—':`${data.poor_accuracy_percentage.toFixed(1)}%`;
    $('gpsTrackWindow').textContent=`最近 ${data.window_hours} h · 显示 ${data.points.length} / ${data.total_point_count} 点`;
    $('gpsTrackMap').hidden=false;
    ensureGpsMap(data.map);
    setTimeout(()=>{if(current())gpsTrackMap?.invalidateSize()},0);
    if(!data.points.length){$('gpsTrackMessage').textContent='该时间窗内没有 GPS 位置记录';gpsTrackMap.setView([39.9,116.4],10);return}
    const segments=[];let segment=[];
    for(const point of data.points){if(point.break_before&&segment.length){segments.push(segment);segment=[]}segment.push([point.lat,point.lon])}if(segment.length)segments.push(segment);
    segments.filter(x=>x.length>1).forEach(x=>L.polyline(x,{color:'#2563a6',weight:4,opacity:.85}).addTo(gpsTrackLayers));
    const first=data.points[0],latest=data.points[data.points.length-1];
    L.circleMarker([first.lat,first.lon],{radius:6,color:'#fff',weight:2,fillColor:'#23834a',fillOpacity:1}).bindTooltip('起点').addTo(gpsTrackLayers);
    L.circleMarker([latest.lat,latest.lon],{radius:7,color:'#fff',weight:2,fillColor:'#c43d3d',fillOpacity:1}).bindTooltip('最新点').addTo(gpsTrackLayers);
    const bounds=L.latLngBounds(data.points.map(x=>[x.lat,x.lon]));bounds.isValid()&&data.points.length>1?gpsTrackMap.fitBounds(bounds,{padding:[24,24],maxZoom:17,animate:false}):gpsTrackMap.setView([latest.lat,latest.lon],16,{animate:false});
    $('gpsTrackMessage').textContent=data.max_gap_seconds>data.gap_warning_seconds?`超过 ${data.gap_warning_seconds} s 的缺失时段已断开显示`:'轨迹连续时段已按时间连接';
  }catch(e){
    if(!current())return;
    clearGpsTrack();
    $('gpsTrackMessage').className='track-message error';$('gpsTrackMessage').textContent=e.message;
  }
}
