<template>
  <view class="privacy-page live-ui" :style="{ '--mp-top': `${nav.top}px` }">
    <view class="page-header">
      <button role="button" tabindex="0" @keydown="activateButton" class="icon-button" aria-label="返回" @click="back"><QIcon name="arrow-left" /></button>
    </view>
    <text class="live-title" role="heading" aria-level="1">{{ sectionMeta.title }}</text>
    <text class="live-muted">{{ sectionMeta.subtitle }}</text>
    <view class="live-card">
      <template v-if="section === 'sensitive'">
        <text class="policy-heading">处理哪些敏感信息</text><text class="policy-copy">你主动提供的症状、既往情况、过敏信息、用药、体征和问诊记录可能包含医疗健康等敏感个人信息。问诊时可以开启“携带我的病历数据”，由智能处理从健康档案中按最近 12 个月、最多 5 份自动选取并一并提交；关闭就不带。请只填写本次服务需要的信息。</text>
        <text class="policy-heading">处理用途</text><text class="policy-copy">这些信息用于整理描述、补充问诊信息、提供就医参考以及管理你保存的健康记录和提醒。智能处理（包含开启“携带我的病历数据”时带上的病历）可能使用第三方工作流服务；提交前请核对你愿意提供的内容。</text>
        <text class="policy-heading">你的选择</text><text class="policy-copy">注册时单独征求敏感信息处理同意。选填信息可以不提供，不知道的情况可以明确填写“不确定”。你可以在账户信息中导出或清空健康数据、注销账户；也可删除单条记录。</text>
      </template>
      <template v-else-if="section === 'disclaimer'">
        <text class="policy-heading">服务边界</text><text class="policy-copy">清诉帮你整理和核对健康信息，但每次问诊的整理结果都不构成诊断，最终判断以医生为准。就医建议、分诊档位和就诊科室只供参考，不能替代当面问诊。</text>
        <text class="policy-heading">设备数据的使用范围</text><text class="policy-copy">清诉可以整理手表等设备记录的步数、睡眠等指标。单日设备变化不能用来判断病情好转或恶化，如有不适请以自己的感受和医生意见为准。</text>
        <text class="policy-heading">覆盖范围与引用用途</text><text class="policy-copy">清诉的资料库暂不覆盖全部症状表现；未覆盖时会说明，并只按紧急程度与就诊科室提供参考，不包含病因判断。</text>
        <text class="policy-heading">服务主体与联系信息</text><text class="policy-copy">本说明由清诉项目组维护，尚未对外提供服务；运营主体与联系方式将在正式上线前补入。上线前请不要在服务中填写真实健康信息。</text>
      </template>
      <template v-else>
        <text class="policy-heading">我们处理的信息</text><text class="policy-copy">注册和登录使用手机号与密码；账户档案可包含称呼、出生日期、性别、城市、既往情况和过敏信息。你使用健康服务时，还会提交症状描述、问诊回答、体征、用药记录及提醒设置。</text>
        <text class="policy-heading">信息用于什么</text><text class="policy-copy">用于账户识别、保存和展示你的记录、整理问诊信息、提供就医参考、安排你选择的健康提醒。问诊智能处理（包含开启“携带我的病历数据”时带上的病历）使用第三方工作流服务。</text>
        <text class="policy-heading">保存与管理</text><text class="policy-copy">账户和健康记录保存在清诉服务中；登录状态保存在你使用的设备上。未保存的问诊有有效期，到期会按清理规则删除。你可以在账户信息中导出、清空健康数据或注销账户，也可以在健康档案中删除单条记录。退出登录会清除本设备的登录状态。</text>
        <text class="policy-heading">可选信息</text><text class="policy-copy">城市等标注为选填的信息可留空。出生日期和性别用于问诊所需的基本档案。选择“不确定”或“未告知”不会被当成明确没有相关情况。</text>
      </template>
    </view>
  </view>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { onLoad } from '@dcloudio/uni-app'
import { activateButton } from '@/components/buttonKeyboard'
import QIcon from '@/components/QIcon.vue'
import nav from '@/utils/mpNav'

type PolicySection = 'privacy' | 'sensitive' | 'disclaimer'
const section = ref<PolicySection>('privacy')
const sectionMeta = computed(() => ({
  privacy: { title: '清诉隐私说明', subtitle: '本页说明当前清诉服务中的信息处理与管理方式。' },
  sensitive: { title: '敏感个人信息处理说明', subtitle: '本页说明当前清诉服务中的信息处理与管理方式。' },
  disclaimer: { title: '免责声明', subtitle: '本页汇总使用清诉时的边界与注意事项。' },
}[section.value]))
onLoad((options) => {
  const requested = options?.section
  section.value = requested === 'sensitive' || requested === 'disclaimer' ? requested : 'privacy'
})
function back() { if (getCurrentPages().length > 1) uni.navigateBack(); else uni.redirectTo({ url: '/pages/chat/index' }) }
</script>

<style scoped>
.privacy-page { max-width: 780px; margin: 0 auto; padding: 0 22px 60px; }
.privacy-page .live-title { margin: 20px 0 12px; }
.policy-heading { display: block; margin: 24px 0 9px; font-size: 17px; font-weight: 600; }
.policy-heading:first-child { margin-top: 0; }
.policy-copy { display: block; white-space: pre-wrap; line-height: 1.9; }
</style>
