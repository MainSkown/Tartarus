import type { Page } from '@playwright/test'
import {
  GUEST_READY_SYSTEM,
  expect,
  expectNoHorizontalOverflow,
  makeDetectedAnalysis,
  mockAnalyses,
  mockEvents,
  mockQuery,
  mockShell,
  mockViews,
  realView,
  screenshotPath,
  test,
  waitForTransitions,
} from './fixtures'
import { ANALYSIS_STATES, ID, analysisWithLan } from './summary-lateral-movement-data'
import type { ArtifactsView, LanSummary } from '../../src/api/types.gen'

const NARROW = { width: 360, height: 900 }

function attacked(): LanSummary {
  const lan = ANALYSIS_STATES.threeHosts as LanSummary
  const attacks: LanSummary['hosts'][number]['attacks'][] = [
    [{ name: 'MS17-010', stages: ['check', 'probe', 'exploit'] }, { name: 'CVE-2099-0001 (example)', stages: ['exploit'] }],
    [{ name: 'MS17-010', stages: ['check'] }],
    [],
  ]
  return { ...lan, hosts: lan.hosts.map((host, index) => ({ ...host, attacks: attacks[index] })) }
}

async function openSummary(page: Page): Promise<void> {
  await mockShell(page, GUEST_READY_SYSTEM)
  await mockAnalyses(page, { items: [analysisWithLan(attacked())] })
  await mockViews(page)
  await mockQuery(page)
  await mockEvents(page)
  await page.goto(`/analyses/${ID}/summary`)
  await expect(page.locator('.lan-attack')).toHaveCount(2)
  await waitForTransitions(page)
}

async function openCapture(page: Page): Promise<void> {
  const view = realView<ArtifactsView>('artifacts')
  const lan_capture = { ...view.dropped[0]!, id: 'capture', name: 'capture.pcap', size: 1_482_330, sha256: null, md5: null, type: null, source_process: null, guest_path: null }
  await mockShell(page, GUEST_READY_SYSTEM)
  await mockAnalyses(page, { items: [makeDetectedAnalysis({ id: 45 })] })
  await mockViews(page, { artifacts: { body: { ...view, lan_capture } } })
  await page.goto('/analyses/45/artifacts')
  await page.locator('.artifact-sub-tabs').getByRole('tab', { name: /^FAKE LAN CAPTURE/ }).click()
  await expect(page.getByText('capture.pcap')).toBeVisible()
  await waitForTransitions(page)
}

for (const [suffix, size] of [['', null], ['-narrow-360', NARROW]] as const) {
  test(`lan-attacks-summary${suffix}`, async ({ page }) => {
    if (size) await page.setViewportSize(size)
    await openSummary(page)
    await expectNoHorizontalOverflow(page)
    await page.screenshot({ path: screenshotPath(`lan-attacks-summary${suffix}`), fullPage: true })
    await page.locator('.lan-host').first().screenshot({ path: screenshotPath(`lan-attacks-host${suffix}`) })
  })

  test(`lan-attacks-capture${suffix}`, async ({ page }) => {
    if (size) await page.setViewportSize(size)
    await openCapture(page)
    await expectNoHorizontalOverflow(page)
    await page.screenshot({ path: screenshotPath(`lan-attacks-capture${suffix}`), fullPage: true })
  })
}
