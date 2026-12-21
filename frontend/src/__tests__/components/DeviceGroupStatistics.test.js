import { mount, flushPromises } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import { createPinia } from 'pinia'
import ElementPlus from 'element-plus'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import DeviceGroup from '../../views/slm/DeviceGroup.vue'

const choosePeriod = async (wrapper, label) => {
  await wrapper.get('.runtime-select .el-select__wrapper').trigger('click')
  await flushPromises()
  const option = [...document.querySelectorAll('.el-select-dropdown__item')]
    .find(item => item.textContent.trim() === label)
  expect(option).toBeTruthy()
  option.click()
  await flushPromises()
}

const cardValues = wrapper => wrapper.findAll('.maintenance-stat-value')
  .map(item => item.text().replace(/\s+/g, ''))

describe('DeviceGroup 装备群历史统计情况', () => {
  let wrapper

  beforeEach(() => {
    localStorage.clear()
    vi.stubGlobal('fetch', vi.fn(async () => ({
      ok: true,
      json: async () => ({ success: true, devices: [] })
    })))
  })

  afterEach(() => {
    wrapper?.unmount()
    document.body.innerHTML = ''
    vi.unstubAllGlobals()
  })

  it('展示新卡片名称，默认最近周期，并可切换已录入与未录入半年周期', async () => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/slm/dashboard', component: DeviceGroup }]
    })
    await router.push('/slm/dashboard')
    await router.isReady()

    wrapper = mount(DeviceGroup, {
      attachTo: document.body,
      global: { plugins: [createPinia(), router, ElementPlus] }
    })
    await flushPromises()

    expect(wrapper.findAll('.maintenance-stat-label').map(item => item.text()))
      .toEqual(['设备打印次数', '故障发生次数', '设备故障率'])
    expect(wrapper.get('.runtime-select').text()).toContain('2026年2月26日—2026年8月30日')
    expect(cardValues(wrapper)).toEqual(['910次', '40次', '4.4%'])

    await choosePeriod(wrapper, '2025年7月1日—2025年12月31日')
    expect(cardValues(wrapper)).toEqual(['901次', '120次', '13.3%'])

    await choosePeriod(wrapper, '2025年1月1日—2025年6月30日')
    expect(cardValues(wrapper)).toEqual(['未录入', '未录入', '未录入'])
  })
})
