import { request } from '@/request'

export interface PrivacyMeta {
  current_version: string
  policy_url: string
  sensitive_policy_url: string
  // 后端这次部署到底会不会把病例放进问诊请求：false 时不渲染「携带我的病例数据」
  carry_cases: boolean
}

export function getPrivacyMeta(): Promise<PrivacyMeta> {
  return request<PrivacyMeta>('/meta/privacy')
}
