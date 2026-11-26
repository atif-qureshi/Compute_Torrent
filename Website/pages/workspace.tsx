import React from 'react'
import Link from 'next/link'
import AppLayout from '../components/AppLayout'
import Icon from '../components/Icon'
import StatusBadge from '../components/StatusBadge'
import { Section, ResourceError } from '../components/UI'
import { CapacitySummary, DataState, Metrics, RunTable, useData } from '../components/Data'
import { connected, isActive, number } from '../lib/portal'

export default function WorkspaceOverview() {
  const { resources, nodes, jobs, models, credit, user } = useData()
  const active = jobs.filter((j) => isActive(j.status))
  const done = jobs.filter((j) => j.status === 'completed')
  const failures = jobs.filter((j) => j.status === 'failed')
  const canInfer = user?.role !== 'worker'

  return (
    <AppLayout
      title="Overview"
      subtitle="Your isolated models, distributed runs, and shared network compute availability."
      actions={
        <div className="inline-actions">
          <Link className="button secondary" href="/hub">
            <Icon name="download" size={15} />
            Download Hub
          </Link>
          {canInfer && (
            <Link className="button" href="/inference">
              <Icon name="plus" size={15} />
              New model run
            </Link>
          )}
        </div>
      }
    >
      <ResourceError names={['nodes', 'jobs', 'credits', 'capacity']} />
      <Metrics
        items={[
          {
            label: 'Network nodes online',
            value: resources.nodes?.updated ? nodes.filter(connected).length : '—',
            note: 'Shared compute pool (hardware only)',
            icon: 'nodes',
          },
          {
            label: 'Your private models',
            value: resources.models?.updated ? models.length : '—',
            note: 'Visible only to your account',
            icon: 'model',
          },
          {
            label: 'Your active / done runs',
            value: resources.jobs?.updated ? `${active.length} / ${done.length}` : '—',
            note: 'Account-isolated run history',
            icon: 'check',
          },
          {
            label: 'Workspace credits',
            value: number(credit?.balance, 2),
            note: 'Demo units · isolated ledger',
            icon: 'wallet',
          },
        ]}
      />
      <div className="hero-strip">
        <div>
          <p className="eyebrow">ISOLATED ACCOUNT WORKSPACE</p>
          <h2>Your models and prompts stay private.</h2>
          <p>
            Upload private models in Private Models or run supported models in Model Studio across shared active nodes. Other
            users can see node hardware specs, never your models or prompts.
          </p>
        </div>
        <div className="hero-art" aria-hidden="true">
          <span>
            <Icon name="nodes" />
          </span>
          —
          <span>
            <Icon name="model" />
          </span>
          —
          <span>
            <Icon name="check" />
          </span>
        </div>
        <Link className="button secondary" href={canInfer ? '/inference' : '/nodes'}>
          {canInfer ? 'Open Model Studio' : 'Inspect Network Nodes'}
          <Icon name="arrow" size={14} />
        </Link>
      </div>

      <div className="grid-two">
        <div>
          <Section
            title="Your recent model runs"
            note="Strictly filtered to your authenticated account."
            action={
              <Link className="text-link" href="/deployments">
                View all runs →
              </Link>
            }
          >
            <DataState name="jobs">
              <RunTable jobs={jobs} compact />
            </DataState>
          </Section>
          <Section title="Workspace attention" note="Issues that may need a closer look.">
            <div className="list-row">
              <div>
                <strong>{failures.length ? 'Review failed runs' : 'No failed runs in this snapshot'}</strong>
                <p>
                  {failures.length
                    ? 'Open the exact error and affected layer assignment before retrying.'
                    : 'Failures and connection issues appear here when reported.'}
                </p>
              </div>
              <Link className="text-link" href="/deployments">
                Inspect →
              </Link>
            </div>
          </Section>
        </div>
        <div>
          <Section title="Shared compute pool" action={<Icon name="nodes" size={17} />}>
            <CapacitySummary />
          </Section>
          <Section title="Infrastructure" note="Component status is separate from inference readiness.">
            {[
              ['Coordinator', resources.health?.data?.status],
              ['Model gateway', resources.capacity?.data?.status],
            ].map(([label, status]) => (
              <div className="list-row" key={label}>
                <span>{label}</span>
                <StatusBadge status={status} />
              </div>
            ))}
            <div className="panel-body">
              <Link className="text-link" href="/monitoring">
                Open monitoring →
              </Link>
            </div>
          </Section>
        </div>
      </div>
    </AppLayout>
  )
}
