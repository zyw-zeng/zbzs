const audioFocusLabels = {
  audio_focus_lost: 'Android 系统音频焦点已中断',
  audio_focus_unavailable: 'Android 暂未取得系统音频焦点',
};

export function audioFocusReason(code) {
  return typeof code === 'string' && Object.hasOwn(audioFocusLabels, code) ? audioFocusLabels[code] : null;
}

const componentFaultLabels = {
  voice_unavailable: '音色不可用', voice_provider_unavailable: '音色供应商未接入',
  tts_unconfigured: '语音服务未配置', tts_timeout: '语音合成超时',
  tts_quota_unavailable: '暂时无法核对 MiniMax 调用额度',
  tts_http_error: '语音服务请求失败', tts_transport_error: '语音服务连接异常',
  tts_provider_error: '语音服务返回错误', tts_invalid_input: '语音合成请求无效', tts_invalid_response: '语音服务响应无效',
  tts_invalid_audio: '音频校验失败', tts_response_too_large: '语音服务响应超过大小限制',
  tts_audio_too_long: '合成音频超过 12 秒', audio_storage_error: '音频存储失败',
  audio_missing: '待播音频缺失', narration_audio_too_long: '讲解音频超过单句时长',
  device_disconnected: '设备已断开', device_route_unavailable: '音频路由不可用',
  device_heartbeat_timeout: '设备心跳超时', device_reconnected: '设备通道已重新连接',
  usb_unavailable: 'USB 路由不可用', device_playback_failed: '设备播放失败', lease_expired: '播报租约已过期',
};

export function componentFaultReason(code) {
  return audioFocusReason(code) || (Object.hasOwn(componentFaultLabels, code) ? componentFaultLabels[code] : null);
}

const labels = {
  user_paused: '用户主动暂停',
  manual_takeover: '用户已接管播报',
  user_stopped: '用户主动结束',
  device_transferred: '同场更换 Android 设备',
  backup_restored: '系统从备份恢复，本场已中断',
  device_disconnected: '设备已断开',
  device_heartbeat_timeout: '设备心跳超时',
  device_reconnected: '设备通道已重新连接',
  device_route_unavailable: '设备音频路由待确认',
  lease_expired: '播报租约已过期',
  usb_unavailable: 'USB 路由不可用',
  source_account_no_room: '抖音账号暂无直播间',
  source_disconnected: '评论源断连',
  source_ended: '抖音直播已结束',
  source_lease_expired: '评论源租约已过期',
  source_not_found: '评论源找不到房间',
  source_offline: '抖音直播间已离线',
  source_unavailable: '评论源不可用',
  source_unknown: '抖音直播状态待确认',
  platform_session_changed: '抖音直播场次已变化',
  access_revoked: '助播访问权限已撤销',
  android_logout: '控制设备已退出登录',
  authorization_revoked: '助播授权已失效',
  disable: '平台已停用该账号',
  entitlement_shortened: '账号有效期已调整',
  installation_revoked: 'Android 设备已停用',
  'reset-password': '平台已重置账号密码',
  password_changed: '商户已修改账号密码',
  faq_withdrawn: '播报使用的常用回复已撤回',
  model_reply_invalidated: '模型回复的授权或资料已变更',
  narration_changed: '播报使用的讲解稿已撤回或变更',
  product_fact_changed: '播报使用的商品资料已撤回或变更',
  voice_disabled: '播报音色已停用',
  reply_policy_blocked: '评论保护规则已中止播报',
};
const statusLabels = { paused: '暂停原因', stopping: '结束原因', ended: '结束原因', stopped: '结束原因',
  failed: '失败原因', interrupted: '中断原因' };

export function sessionStatusReason({ status, status_reason_code: code }) {
  if (!Object.hasOwn(statusLabels, status)) return null;
  const label = typeof code === 'string' && Object.hasOwn(labels, code) ? labels[code] : null;
  return [statusLabels[status], audioFocusReason(code) || label || '暂无记录'];
}
