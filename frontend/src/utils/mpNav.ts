// 自定义导航页必须自己让出状态栏和右上角胶囊；这两个值只有小程序端存在。
type NavInsets = { top: number; right: number }

let insets: NavInsets = { top: 0, right: 0 }

// #ifdef MP-WEIXIN
const info = uni.getWindowInfo()
const capsule = uni.getMenuButtonBoundingClientRect()
insets = {
  top: info.statusBarHeight ?? 0,
  // 胶囊宽度 + 右外边距 + 8px 呼吸空间，供顶栏右侧按钮组让位
  right: info.windowWidth - capsule.left + 8,
}
// #endif

export default insets
