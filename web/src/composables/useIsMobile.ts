import { onBeforeUnmount, onMounted, ref } from 'vue'

/** 响应式判断当前是否为窄屏（默认 768px）。 */
export function useIsMobile(breakpoint = 768) {
  const isMobile = ref(window.innerWidth < breakpoint)
  const update = () => {
    isMobile.value = window.innerWidth < breakpoint
  }

  onMounted(() => window.addEventListener('resize', update))
  onBeforeUnmount(() => window.removeEventListener('resize', update))

  return isMobile
}
