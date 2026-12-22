import { FormEvent, Fragment, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'

import { apiDelete, apiGet, apiPatch, apiPost, apiPut } from '../api/client'
import {
  AttachmentManager,
  AttachmentPicker,
  uploadOwnerAttachment,
  type AttachmentOwner,
} from '../AttachmentManager'
import type {
  Account,
  RealEstateAsset,
  RecurringSeries,
  RecurringType,
  RentalCharge,
  RentalChargeKind,
  RentalChargeStatement,
  RentalExpense,
  RentalExpenseKind,
  RentalFrequency,
  RentalLease,
  RentalPayment,
  RentalRentPeriod,
  RentalSummary,
  RentStatus,
} from '../api/types'
import { routeHash, type RentalTab, type Route } from '../routing'
import {
  DatePicker,
  EmptyState,
  Field,
  FormInput,
  FormSelect,
  FormTextarea,
  Icon,
  LinkedEntityLink,
  MetricCard,
  Modal,
  Panel,
  StatusBadge,
  chartTooltipStyle,
  compactMoney,
  errorMessage,
  formatDate,
  formatMonth,
  localDateInputValue,
  maskNumericValue,
  monthBoundaryDate,
  monthInputValue,
  money,
  shortMonth,
} from '../ui'

const RENTAL_PROPERTY_TYPES = new Set(['rental', 'commercial'])

const chargeKindLabels: Record<RentalChargeKind, string> = {
  condo_fees: 'Charges de copropriété',
  insurance: 'Assurance (PNO)',
  property_tax: 'Taxe foncière',
  management: 'Honoraires de gestion',
  utilities: 'Énergie / eau',
  other: 'Autre charge',
}

const expenseKindLabels: Record<RentalExpenseKind, string> = {
  works: 'Travaux',
  repair: 'Réparation',
  furniture: 'Mobilier / équipement',
  fees: 'Honoraires / frais',
  tax: 'Impôt ou taxe',
  other: 'Autre',
}

const frequencyLabels: Record<RentalFrequency, string> = {
  monthly: 'mensuelle',
  quarterly: 'trimestrielle',
  yearly: 'annuelle',
}

const rentStatusLabels: Record<RentStatus, { label: string; tone: 'positive' | 'warning' | 'negative' | 'neutral' }> = {
  paid: { label: 'Encaissé', tone: 'positive' },
  partial: { label: 'Partiel', tone: 'warning' },
  unpaid: { label: 'Impayé', tone: 'negative' },
  upcoming: { label: 'À venir', tone: 'neutral' },
}

const roundCents = (value: number) => Math.round((value + Number.EPSILON) * 100) / 100

const percent = (value: string | null) =>
  maskNumericValue(`${Number(value ?? 0).toLocaleString('fr-FR', { maximumFractionDigits: 2 })} %`)

type RecurringChoice = { seriesId: number | null; accountId: number | null }

export function RentalView({
  tab,
  assetId,
  navigate,
  profileId,
}: {
  tab: RentalTab
  assetId?: number
  navigate: (route: Route) => void
  profileId: number
}) {
  const queryClient = useQueryClient()
  const currentYear = new Date().getFullYear()
  const [year, setYear] = useState(currentYear)

  const leases = useQuery({
    queryKey: ['rental', 'leases', profileId],
    queryFn: () => apiGet<RentalLease[]>('/rental/leases'),
  })
  const charges = useQuery({
    queryKey: ['rental', 'charges', profileId],
    queryFn: () => apiGet<RentalCharge[]>('/rental/charges'),
  })
  const statements = useQuery({
    queryKey: ['rental', 'statements', profileId],
    queryFn: () => apiGet<RentalChargeStatement[]>('/rental/statements'),
  })
  const expenses = useQuery({
    queryKey: ['rental', 'expenses', profileId, year],
    queryFn: () => apiGet<RentalExpense[]>(`/rental/expenses?year=${year}`),
  })
  const assets = useQuery({
    queryKey: ['real-estate', profileId],
    queryFn: () => apiGet<RealEstateAsset[]>('/real-estate'),
  })
  const recurringSeries = useQuery({
    queryKey: ['recurring-series', profileId],
    queryFn: () => apiGet<RecurringSeries[]>('/recurring'),
  })
  const accounts = useQuery({
    queryKey: ['rental', 'accounts', profileId],
    queryFn: () => apiGet<Account[]>('/accounts'),
  })
  const loadError = [
    leases.error,
    charges.error,
    statements.error,
    expenses.error,
    assets.error,
  ].find(Boolean)

  const rentalAssets = useMemo(() => {
    const usedIds = new Set([
      ...(leases.data ?? []).map((lease) => lease.asset_id),
      ...(charges.data ?? []).map((charge) => charge.asset_id),
    ])
    return (assets.data ?? []).filter(
      (asset) => RENTAL_PROPERTY_TYPES.has(asset.property_type) || usedIds.has(asset.id),
    )
  }, [assets.data, leases.data, charges.data])
  // One property alone is always selected; with several, the URL picks one or "all".
  const selectedAssetId = rentalAssets.some((asset) => asset.id === assetId)
    ? assetId
    : rentalAssets.length === 1
      ? rentalAssets[0].id
      : undefined
  const groupByAsset = selectedAssetId === undefined && rentalAssets.length > 1
  const matchesAsset = (id: number) => selectedAssetId === undefined || selectedAssetId === id
  const summary = useQuery({
    queryKey: ['rental', 'summary', profileId, year, selectedAssetId ?? 'all'],
    queryFn: () => apiGet<RentalSummary>(
      `/rental/summary?year=${year}${selectedAssetId ? `&asset_id=${selectedAssetId}` : ''}`,
    ),
    enabled: assets.isSuccess && leases.isSuccess && charges.isSuccess,
  })
  const seriesById = useMemo(
    () => new Map((recurringSeries.data ?? []).map((series) => [series.id, series])),
    [recurringSeries.data],
  )
  const assetNames = useMemo(
    () => new Map((assets.data ?? []).map((asset) => [asset.id, asset.name])),
    [assets.data],
  )

  const refresh = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ['rental'] }),
      queryClient.invalidateQueries({ queryKey: ['recurring-series'] }),
      queryClient.invalidateQueries({ queryKey: ['budget-overview'] }),
      queryClient.invalidateQueries({ queryKey: ['overview'] }),
    ])
  }

  const [leaseModal, setLeaseModal] = useState<{ open: boolean; lease?: RentalLease }>({ open: false })
  const [chargeModal, setChargeModal] = useState<{
    open: boolean
    charge?: RentalCharge
    kind?: RentalChargeKind
  }>({ open: false })
  const [statementModal, setStatementModal] = useState<{
    open: boolean
    statement?: RentalChargeStatement
    charge?: RentalCharge
    period?: string
  }>({ open: false })
  const [expenseModal, setExpenseModal] = useState<{ open: boolean; expense?: RentalExpense }>({ open: false })
  const [expandedAttachments, setExpandedAttachments] = useState<string | null>(null)
  const toggleAttachments = (key: string) => setExpandedAttachments((current) => (current === key ? null : key))

  const deleteMutation = useMutation({
    mutationFn: (path: string) => apiDelete(path),
    onSuccess: refresh,
  })

  const firstError = loadError ?? summary.error
  const hasProperties = rentalAssets.length > 0
  const assetOrder = new Map(rentalAssets.map((asset, index) => [asset.id, index]))
  const byAsset = <T extends { asset_id: number }>(items: T[]): T[] =>
    groupByAsset
      ? [...items].sort((left, right) => (assetOrder.get(left.asset_id) ?? 0) - (assetOrder.get(right.asset_id) ?? 0))
      : items
  const assetHeading = <T extends { asset_id: number }>(items: T[], index: number) =>
    groupByAsset && (index === 0 || items[index - 1].asset_id !== items[index].asset_id) ? (
      <h3 className="rental-asset-heading" key={`heading-${items[index].asset_id}-${index}`}>
        <Icon name="home" /> {assetNames.get(items[index].asset_id)}
      </h3>
    ) : null
  const visibleLeases = byAsset((leases.data ?? []).filter((lease) => matchesAsset(lease.asset_id)))
  const visibleCharges = byAsset((charges.data ?? []).filter((charge) => matchesAsset(charge.asset_id)))
  const rentLeases = visibleLeases.filter((lease) =>
    Number(lease.start_date.slice(0, 4)) <= year
    && (!lease.end_date || Number(lease.end_date.slice(0, 4)) >= year))
  const managementFees = visibleCharges.filter((charge) => charge.kind === 'management')
  const visibleExpenses = byAsset((expenses.data ?? []).filter((expense) => matchesAsset(expense.asset_id)))
  const statementItems = byAsset([
    ...visibleCharges.flatMap((charge) =>
      charge.missing_statement_periods.map((period) => ({
        kind: 'missing' as const,
        asset_id: charge.asset_id,
        charge,
        period,
      })),
    ),
    ...(statements.data ?? [])
      .filter((statement) => matchesAsset(statement.asset_id))
      .map((statement) => ({ kind: 'statement' as const, asset_id: statement.asset_id, statement })),
  ])
  const chartData = (summary.data?.months ?? []).map((point) => ({
    mois: shortMonth(point.period),
    loyers: Number(point.rent_received),
    charges: Number(point.charges),
    exceptionnels: Number(point.exceptional_expenses),
  }))
  const yearOptions = Array.from({ length: 6 }, (_, index) => currentYear + 1 - index)

  const chargeCard = (charge: RentalCharge) => {
    const series = charge.recurring_series_id ? seriesById.get(charge.recurring_series_id) : undefined
    return (
      <article className="work-contract-card">
        <span className="work-list-icon">
          <Icon name={charge.kind === 'insurance' ? 'lock' : 'recurring'} />
        </span>
        <span className="work-list-copy">
          <span className="work-list-heading">
            <strong>{charge.label}</strong>
            <StatusBadge tone={charge.active ? 'positive' : 'neutral'}>
              {charge.active ? 'Active' : 'Terminée'}
            </StatusBadge>
            <StatusBadge>{chargeKindLabels[charge.kind]}</StatusBadge>
          </span>
          <small>
            {charge.asset_name}
            {charge.provider ? ` · ${charge.provider}` : ''}
            {' · '}échéance {frequencyLabels[charge.frequency]} depuis {formatMonth(monthInputValue(charge.start_date))}
          </small>
          <small>
            {charge.fee_rate !== null
              && `${percent(charge.fee_rate)} HT des loyers encaissés + TVA ${percent(charge.fee_vat_rate)} · `}
            {money(charge.annual_amount)} par an
            {charge.statement_expected ? ' · décompte attendu à chaque période' : ''}
          </small>
          {series && (
            <span className="linked-entities work-contract-links">
              <LinkedEntityLink
                href={routeHash({ name: 'budget', tab: 'recurring', focusId: series.id })}
                icon="recurring"
                label={`Dépense récurrente : ${series.label}`}
              />
            </span>
          )}
        </span>
        <span className="work-list-value">
          <strong>{money(charge.amount)}</strong>
          <small>{charge.fee_rate !== null ? 'TTC par mois, prévu' : 'par échéance'}</small>
        </span>
        <span className="row-actions">
          <button
            className="icon-action"
            type="button"
            aria-label={`Modifier la charge ${charge.label}`}
            onClick={() => setChargeModal({ open: true, charge })}
          >
            <Icon name="edit" />
          </button>
          <button
            className="icon-action destructive-button"
            type="button"
            aria-label={`Supprimer la charge ${charge.label}`}
            onClick={() => {
              if (window.confirm(`Supprimer la charge ${charge.label} ? Les décomptes sont conservés.`)) {
                deleteMutation.mutate(`/rental/charges/${charge.id}`)
              }
            }}
          >
            <Icon name="trash" />
          </button>
        </span>
      </article>
    )
  }

  const switchAsset = (id?: number) => navigate({ name: 'rental', tab, ...(id ? { assetId: id } : {}) })
  const propertyTabs = rentalAssets.length > 1 && (
    <nav className="rental-property-tabs" aria-label="Biens loués">
      <button
        className={selectedAssetId === undefined ? 'active' : ''}
        type="button"
        onClick={() => switchAsset()}
      >
        Tous les biens
      </button>
      {rentalAssets.map((asset) => (
        <button
          key={asset.id}
          className={selectedAssetId === asset.id ? 'active' : ''}
          type="button"
          onClick={() => switchAsset(asset.id)}
        >
          <Icon name="home" /> {asset.name}
        </button>
      ))}
    </nav>
  )
  const filters = tab !== 'charges' && (
    <div className="header-actions rental-filters">
      <FormSelect
        className="work-payslip-filter"
        aria-label="Année"
        value={year}
        onChange={(event) => setYear(Number(event.target.value))}
      >
        {yearOptions.map((option) => (
          <option key={option} value={option}>{option}</option>
        ))}
      </FormSelect>
    </div>
  )


  return (
    <div className="view-stack">
      <nav className="module-tabs" aria-label="Gestion locative">
        {([
          ['overview', 'grid', 'Tableau de bord'],
          ['rents', 'receipt', 'Baux et loyers'],
          ['charges', 'recurring', 'Charges et décomptes'],
          ['expenses', 'edit', 'Frais exceptionnels'],
        ] as const).map(([id, icon, label]) => (
          <button
            key={id}
            className={tab === id ? 'active' : ''}
            type="button"
            onClick={() => navigate({ name: 'rental', tab: id, ...(selectedAssetId && rentalAssets.length > 1 ? { assetId: selectedAssetId } : {}) })}
          >
            <Icon name={icon} /> {label}
          </button>
        ))}
      </nav>

      {propertyTabs}

      {firstError && (
        <div className="error-banner" role="alert">
          Impossible de charger la gestion locative : {errorMessage(firstError)}
        </div>
      )}

      {!hasProperties && assets.isSuccess && (
        <Panel title="Aucun bien locatif" subtitle="La gestion locative s'appuie sur vos biens immobiliers">
          <EmptyState
            icon="home"
            title="Déclarez d'abord votre bien"
            text="Ajoutez un bien de type « Bien locatif » ou « Commercial » dans Patrimoine, puis revenez ici pour suivre bail, loyers et charges."
            action={(
              <button
                className="primary-button"
                type="button"
                onClick={() => navigate({ name: 'wealth', tab: 'real-estate' })}
              >
                <Icon name="home" /> Ouvrir l'immobilier
              </button>
            )}
          />
        </Panel>
      )}

      {hasProperties && tab === 'overview' && (
        <div className="view-stack">
          {filters}
          <section className="metric-grid">
            <MetricCard
              label={`Loyers encaissés ${year}`}
              value={money(summary.data?.rent_received)}
              detail={`Attendus à date : ${money(summary.data?.rent_due_to_date)}`}
              icon="receipt"
              tone="positive"
            />
            <MetricCard
              label="Loyers impayés"
              value={money(summary.data?.outstanding_rent)}
              detail="Échéances passées non soldées ou à renseigner"
              icon="alert"
              tone={Number(summary.data?.outstanding_rent ?? 0) > 0 ? 'negative' : undefined}
            />
            <MetricCard
              label="Charges et frais"
              value={money(
                Number(summary.data?.charges ?? 0) + Number(summary.data?.exceptional_expenses ?? 0),
              )}
              detail={`Dont exceptionnels : ${money(summary.data?.exceptional_expenses)}`}
              icon="recurring"
            />
            <MetricCard
              label="Revenu locatif net"
              value={money(summary.data?.net_income)}
              detail="Encaissé moins charges et frais"
              icon="trend"
              tone={Number(summary.data?.net_income ?? 0) >= 0 ? 'positive' : 'negative'}
            />
          </section>

          <section className="dashboard-grid">
            <Panel title="Flux mensuels" subtitle={`Loyers encaissés, charges et frais en ${year}`}>
              <div className="chart-container">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={chartData} margin={{ top: 12, right: 12, left: -8, bottom: 0 }}>
                    <CartesianGrid stroke="var(--line)" strokeDasharray="4 5" vertical={false} />
                    <XAxis dataKey="mois" axisLine={false} tickLine={false} tick={{ fill: 'var(--muted)', fontSize: 12 }} />
                    <YAxis axisLine={false} tickLine={false} tick={{ fill: 'var(--muted)', fontSize: 12 }} tickFormatter={compactMoney} />
                    <Tooltip contentStyle={chartTooltipStyle} formatter={(value: unknown) => money(Number(value ?? 0))} />
                    <Legend />
                    <Bar dataKey="loyers" name="Loyers encaissés" fill="#16c79a" radius={[4, 4, 0, 0]} />
                    <Bar dataKey="charges" name="Charges" fill="#8758f6" radius={[4, 4, 0, 0]} />
                    <Bar dataKey="exceptionnels" name="Frais exceptionnels" fill="#f7b500" radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </Panel>

            <Panel title="Rentabilité par bien" subtitle="Rendements calculés sur le prix d'achat">
              <div className="work-contract-list">
                {(summary.data?.properties ?? [])
                  .filter((property) => matchesAsset(property.asset_id))
                  .map((property) => (
                    <article className="work-contract-card" key={property.asset_id}>
                      <span className="work-list-icon"><Icon name="home" /></span>
                      <span className="work-list-copy">
                        <span className="work-list-heading">
                          <strong>{property.asset_name}</strong>
                          <StatusBadge tone={property.active_lease_count > 0 ? 'positive' : 'warning'}>
                            {property.active_lease_count > 0 ? 'Loué' : 'Vacant'}
                          </StatusBadge>
                          {property.missing_statement_count > 0 && (
                            <StatusBadge tone="warning">
                              {property.missing_statement_count} décompte(s) manquant(s)
                            </StatusBadge>
                          )}
                        </span>
                        <small>
                          Rendement brut {maskNumericValue(property.gross_yield ? `${property.gross_yield} %` : '—')}
                          {' · '}net {maskNumericValue(property.net_yield ? `${property.net_yield} %` : '—')}
                          {' · '}occupation {maskNumericValue(`${property.occupancy_rate} %`)}
                        </small>
                        <small>
                          Encaissé {money(property.rent_received)} · Charges {money(property.charges)}
                          {' · '}Frais {money(property.exceptional_expenses)}
                          {Number(property.outstanding_rent) > 0 && ` · Impayés ${money(property.outstanding_rent)}`}
                        </small>
                      </span>
                      <span className="work-list-value">
                        <strong>{money(property.net_income)}</strong>
                        <small>net {year}</small>
                      </span>
                    </article>
                  ))}
              </div>
            </Panel>
          </section>
        </div>
      )}

      {hasProperties && tab === 'rents' && (
        <div className="view-stack">
          {filters}
          <Panel
            title="Honoraires de gestion"
            subtitle="Société qui gère le bien et montant facturé, déduits du revenu net"
            className="work-action-panel"
            action={(
              <button
                className="secondary-button"
                type="button"
                onClick={() => setChargeModal({ open: true, kind: 'management' })}
              >
                <Icon name="plus" /> Ajouter des honoraires
              </button>
            )}
          >
            {managementFees.length > 0 ? (
              <div className="work-contract-list">
                {managementFees.map((charge, index) => (
                  <Fragment key={charge.id}>
                    {assetHeading(managementFees, index)}
                    {chargeCard(charge)}
                  </Fragment>
                ))}
              </div>
            ) : (
              <EmptyState
                title="Aucun honoraire de gestion"
                text="Si une société gère la location, indiquez son nom et le montant de ses honoraires."
              />
            )}
          </Panel>

          <Panel
            title="Baux"
            subtitle="Locataires, loyers et série récurrente de revenu liée au budget"
            className="work-action-panel"
            action={(
              <button className="primary-button" type="button" onClick={() => setLeaseModal({ open: true })}>
                <Icon name="plus" /> Nouveau bail
              </button>
            )}
          >
            {visibleLeases.length > 0 ? (
              <div className="work-contract-list">
                {visibleLeases.map((lease, index) => {
                  const series = lease.recurring_series_id ? seriesById.get(lease.recurring_series_id) : undefined
                  return (
                    <div key={lease.id}>
                      {assetHeading(visibleLeases, index)}
                      <article className="work-contract-card">
                        <span className="work-list-icon"><Icon name="family" /></span>
                        <span className="work-list-copy">
                          <span className="work-list-heading">
                            <strong>{lease.tenant_name}</strong>
                            <StatusBadge tone={lease.active ? 'positive' : 'neutral'}>
                              {lease.active ? 'En cours' : 'Terminé'}
                            </StatusBadge>
                            <StatusBadge>{lease.furnished ? 'Meublé' : 'Nu'}</StatusBadge>
                          </span>
                          <small>
                            {lease.asset_name} ·{' '}
                            {lease.end_date
                              ? `Du ${formatDate(lease.start_date)} au ${formatDate(lease.end_date)}`
                              : `Depuis le ${formatDate(lease.start_date)}`}
                          </small>
                          <small>
                            Loyer {money(lease.rent_amount)} + charges {money(lease.charges_amount)}
                            {' · '}échéance le {maskNumericValue(String(lease.payment_day))}
                            {' · '}dépôt {money(lease.deposit_amount)}
                          </small>
                          {series ? (
                            <span className="linked-entities work-contract-links">
                              <LinkedEntityLink
                                href={routeHash({ name: 'budget', tab: 'recurring', focusId: series.id })}
                                icon="recurring"
                                label={`Revenu récurrent : ${series.label}`}
                              />
                            </span>
                          ) : (
                            <small>Aucune série récurrente liée : ce loyer n'apparaît pas dans le budget.</small>
                          )}
                        </span>
                        <span className="work-list-value">
                          <strong>{money(lease.monthly_total)}</strong>
                          <small>par mois</small>
                        </span>
                        <span className="row-actions">
                          <button
                            className="icon-action"
                            type="button"
                            aria-label={`Modifier le bail de ${lease.tenant_name}`}
                            onClick={() => setLeaseModal({ open: true, lease })}
                          >
                            <Icon name="edit" />
                          </button>
                          <button
                            className="icon-action destructive-button"
                            type="button"
                            aria-label={`Supprimer le bail de ${lease.tenant_name}`}
                            onClick={() => {
                              if (window.confirm(`Supprimer le bail de ${lease.tenant_name} et ses encaissements ?`)) {
                                deleteMutation.mutate(`/rental/leases/${lease.id}`)
                              }
                            }}
                          >
                            <Icon name="trash" />
                          </button>
                        </span>
                      </article>
                    </div>
                  )
                })}
              </div>
            ) : (
              <EmptyState
                title="Aucun bail"
                text="Créez un bail pour suivre les loyers attendus et encaissés, et lier le revenu au budget récurrent."
              />
            )}
          </Panel>

          {visibleLeases.length > 0 && (
            <Panel
              title="Loyers"
              subtitle={`Encaissements et quittances, mois par mois en ${year}`}
              className="work-action-panel"
            >
              {rentLeases.length > 0 ? rentLeases.map((lease) => (
                <RentList
                  key={lease.id}
                  lease={lease}
                  year={year}
                  profileId={profileId}
                  showHeading={rentLeases.length > 1}
                  expandedAttachments={expandedAttachments}
                  toggleAttachments={toggleAttachments}
                  onChanged={refresh}
                />
              )) : (
                <EmptyState title="Aucun loyer" text={`Aucun bail en cours en ${year}.`} />
              )}
            </Panel>
          )}
        </div>
      )}

      {hasProperties && tab === 'charges' && (
        <div className="view-stack">
          {filters}
          <Panel
            title="Charges du bien"
            subtitle="Copropriété (trimestrielle par défaut), assurance, taxe foncière… liées au budget récurrent"
            className="work-action-panel"
            action={(
              <button className="primary-button" type="button" onClick={() => setChargeModal({ open: true })}>
                <Icon name="plus" /> Nouvelle charge
              </button>
            )}
          >
            {visibleCharges.length > 0 ? (
              <div className="work-contract-list">
                {visibleCharges.map((charge, index) => (
                  <Fragment key={charge.id}>
                    {assetHeading(visibleCharges, index)}
                    {chargeCard(charge)}
                  </Fragment>
                ))}
              </div>
            ) : (
              <EmptyState
                title="Aucune charge"
                text="Ajoutez les charges de copropriété, l'assurance propriétaire non occupant ou la taxe foncière du bien."
              />
            )}
          </Panel>

          <Panel
            title="Décomptes de charges"
            subtitle="Montants réels et pièces justificatives, période par période"
            className="work-action-panel"
            action={(
              <button className="primary-button" type="button" onClick={() => setStatementModal({ open: true })}>
                <Icon name="plus" /> Ajouter un décompte
              </button>
            )}
          >
            {statementItems.length > 0 ? (
              <div className="work-payslip-list">
                {statementItems.map((item, index) => {
                  const heading = assetHeading(statementItems, index)
                  if (item.kind === 'missing') {
                    const { charge, period } = item
                    return (
                    <Fragment key={`missing-${charge.id}-${period}`}>
                    {heading}
                  <article className="work-payslip-card missing-payslip-card" key={`missing-${charge.id}-${period}`}>
                    <span className="work-list-icon"><Icon name="alert" /></span>
                    <span className="work-list-copy">
                      <span className="work-list-heading"><strong>{periodLabel(period, charge.frequency)}</strong></span>
                      <small>{charge.label} · {charge.asset_name}</small>
                    </span>
                    <span className="work-list-value"><strong>Décompte manquant</strong></span>
                    <span className="row-actions">
                      <button
                        className="secondary-button small-button missing-payslip-create"
                        type="button"
                        onClick={() => setStatementModal({ open: true, charge, period })}
                      >
                        <Icon name="plus" /> Ajouter
                      </button>
                    </span>
                  </article>
                    </Fragment>
                    )
                  }
                  const statement = item.statement
                  const charge = charges.data?.find((item) => item.id === statement.charge_id)
                  const key = `statement-${statement.id}`
                  return (
                    <Fragment key={statement.id}>
                    {heading}
                    <article className="work-payslip-card">
                      <span className="work-list-icon"><Icon name="receipt" /></span>
                      <span className="work-list-copy">
                        <span className="work-list-heading">
                          <strong>{periodLabel(statement.period, charge?.frequency ?? 'monthly')}</strong>
                          {Number(statement.recoverable_amount) > 0 && (
                            <StatusBadge>Récupérable {money(statement.recoverable_amount)}</StatusBadge>
                          )}
                        </span>
                        <small>
                          {charge?.label ?? 'Décompte libre'} · {assetNames.get(statement.asset_id) ?? ''}
                          {charge && ` · prévu ${money(charge.amount)}`}
                        </small>
                        {statement.notes && <small>{statement.notes}</small>}
                      </span>
                      <span className="work-list-value">
                        <strong>{money(statement.amount)}</strong>
                        <small>montant réel</small>
                      </span>
                      <span className="row-actions">
                        <AttachmentToggle
                          count={statement.attachment_count}
                          expanded={expandedAttachments === key}
                          onToggle={() => toggleAttachments(key)}
                        />
                        <button
                          className="icon-action"
                          type="button"
                          aria-label="Modifier le décompte"
                          onClick={() => setStatementModal({ open: true, statement })}
                        >
                          <Icon name="edit" />
                        </button>
                        <button
                          className="icon-action destructive-button"
                          type="button"
                          aria-label="Supprimer le décompte"
                          onClick={() => {
                            if (window.confirm('Supprimer ce décompte et ses pièces jointes ?')) {
                              deleteMutation.mutate(`/rental/statements/${statement.id}`)
                            }
                          }}
                        >
                          <Icon name="trash" />
                        </button>
                      </span>
                      {expandedAttachments === key && (
                        <div className="entity-attachment-panel">
                          <AttachmentManager owner={{ kind: 'rental-statement', statementId: statement.id }} readOnly={false} />
                        </div>
                      )}
                    </article>
                    </Fragment>
                  )
                })}
              </div>
            ) : (
              <EmptyState
                title="Aucun décompte"
                text="Les décomptes du syndic ou du gestionnaire se rangent ici avec leur PDF."
              />
            )}
          </Panel>
        </div>
      )}

      {hasProperties && tab === 'expenses' && (
        <div className="view-stack">
          {filters}
          <Panel
            title="Frais exceptionnels"
            subtitle={`Travaux, réparations et dépenses ponctuelles en ${year}`}
            className="work-action-panel"
            action={(
              <button className="primary-button" type="button" onClick={() => setExpenseModal({ open: true })}>
                <Icon name="plus" /> Ajouter un frais
              </button>
            )}
          >
            {visibleExpenses.length > 0 ? (
              <div className="work-payslip-list">
                {visibleExpenses.map((expense, index) => {
                  const key = `expense-${expense.id}`
                  return (
                    <Fragment key={expense.id}>
                    {assetHeading(visibleExpenses, index)}
                    <article className="work-payslip-card">
                      <span className="work-list-icon"><Icon name="edit" /></span>
                      <span className="work-list-copy">
                        <span className="work-list-heading">
                          <strong>{expense.label}</strong>
                          <StatusBadge>{expenseKindLabels[expense.kind]}</StatusBadge>
                        </span>
                        <small>{formatDate(expense.spent_on)} · {assetNames.get(expense.asset_id) ?? ''}</small>
                        {expense.notes && <small>{expense.notes}</small>}
                      </span>
                      <span className="work-list-value">
                        <strong>{money(expense.amount)}</strong>
                      </span>
                      <span className="row-actions">
                        <AttachmentToggle
                          count={expense.attachment_count}
                          expanded={expandedAttachments === key}
                          onToggle={() => toggleAttachments(key)}
                        />
                        <button
                          className="icon-action"
                          type="button"
                          aria-label={`Modifier ${expense.label}`}
                          onClick={() => setExpenseModal({ open: true, expense })}
                        >
                          <Icon name="edit" />
                        </button>
                        <button
                          className="icon-action destructive-button"
                          type="button"
                          aria-label={`Supprimer ${expense.label}`}
                          onClick={() => {
                            if (window.confirm(`Supprimer « ${expense.label} » et ses factures ?`)) {
                              deleteMutation.mutate(`/rental/expenses/${expense.id}`)
                            }
                          }}
                        >
                          <Icon name="trash" />
                        </button>
                      </span>
                      {expandedAttachments === key && (
                        <div className="entity-attachment-panel">
                          <AttachmentManager owner={{ kind: 'rental-expense', expenseId: expense.id }} readOnly={false} />
                        </div>
                      )}
                    </article>
                    </Fragment>
                  )
                })}
              </div>
            ) : (
              <EmptyState title="Aucun frais exceptionnel" text={`Aucune dépense ponctuelle enregistrée en ${year}.`} />
            )}
          </Panel>
        </div>
      )}

      {leaseModal.open && (
        <LeaseFormModal
          lease={leaseModal.lease}
          assets={rentalAssets}
          defaultAssetId={selectedAssetId}
          recurringSeries={recurringSeries.data ?? []}
          accounts={accounts.data ?? []}
          onClose={() => setLeaseModal({ open: false })}
          onSuccess={async () => {
            setLeaseModal({ open: false })
            await refresh()
          }}
        />
      )}
      {chargeModal.open && (
        <ChargeFormModal
          charge={chargeModal.charge}
          defaultKind={chargeModal.kind}
          leases={leases.data ?? []}
          assets={rentalAssets}
          defaultAssetId={selectedAssetId}
          recurringSeries={recurringSeries.data ?? []}
          accounts={accounts.data ?? []}
          onClose={() => setChargeModal({ open: false })}
          onSuccess={async () => {
            setChargeModal({ open: false })
            await refresh()
          }}
        />
      )}
      {statementModal.open && (
        <StatementFormModal
          statement={statementModal.statement}
          presetCharge={statementModal.charge}
          presetPeriod={statementModal.period}
          assets={rentalAssets}
          defaultAssetId={selectedAssetId}
          charges={charges.data ?? []}
          onClose={() => setStatementModal({ open: false })}
          onSuccess={async () => {
            setStatementModal({ open: false })
            await refresh()
          }}
        />
      )}
      {expenseModal.open && (
        <ExpenseFormModal
          expense={expenseModal.expense}
          assets={rentalAssets}
          defaultAssetId={selectedAssetId}
          onClose={() => setExpenseModal({ open: false })}
          onSuccess={async () => {
            setExpenseModal({ open: false })
            await refresh()
          }}
        />
      )}
    </div>
  )
}

function AttachmentToggle({
  count,
  expanded,
  onToggle,
}: {
  count: number
  expanded: boolean
  onToggle: () => void
}) {
  return (
    <button
      className="icon-action attachment-button"
      type="button"
      aria-label={`Pièces jointes${count > 0 ? ` (${count})` : ''}`}
      aria-expanded={expanded}
      onClick={onToggle}
    >
      <Icon name="attachment" />
      {count > 0 && <span className="attachment-count-badge">{count}</span>}
    </button>
  )
}

function RentList({
  lease,
  year,
  profileId,
  showHeading,
  expandedAttachments,
  toggleAttachments,
  onChanged,
}: {
  lease: RentalLease
  showHeading: boolean
  year: number
  profileId: number
  expandedAttachments: string | null
  toggleAttachments: (key: string) => void
  onChanged: () => Promise<void>
}) {
  const rents = useQuery({
    queryKey: ['rental', 'rents', profileId, lease.id, year],
    queryFn: () => apiGet<RentalRentPeriod[]>(`/rental/leases/${lease.id}/rents?year=${year}`),
  })
  const [paymentModal, setPaymentModal] = useState<RentalRentPeriod | null>(null)
  const quickPay = useMutation({
    mutationFn: (rent: RentalRentPeriod) =>
      apiPut<RentalPayment>(`/rental/leases/${lease.id}/payments`, {
        period: rent.period,
        amount_received: rent.amount_due,
        received_on: rent.due_date <= localDateInputValue() ? rent.due_date : localDateInputValue(),
      }),
    onSuccess: onChanged,
  })
  const removePayment = useMutation({
    mutationFn: (rent: RentalRentPeriod) => apiDelete(`/rental/leases/${lease.id}/payments/${rent.period}`),
    onSuccess: onChanged,
  })

  const editButton = (rent: RentalRentPeriod) => (
    <button
      className="icon-action"
      type="button"
      aria-label={`Saisir l'encaissement de ${formatMonth(rent.period)}`}
      onClick={() => setPaymentModal(rent)}
    >
      <Icon name="edit" />
    </button>
  )
  // Most recent month first, like every other history list.
  const items = [...(rents.data ?? [])].reverse()

  return (
    <div className="work-payslip-list">
      {showHeading && (
        <h3 className="rental-asset-heading">
          <Icon name="family" /> {lease.tenant_name} · {lease.asset_name}
        </h3>
      )}
      {rents.error && <p className="form-error">{errorMessage(rents.error)}</p>}
      {items.map((rent) => {
        // Nothing entered for a past due date: to fill in, not (yet) an unpaid rent.
        if (rent.payment_id === null && rent.status === 'unpaid') {
          return (
            <article className="work-payslip-card missing-payslip-card" key={rent.period}>
              <span className="work-list-icon"><Icon name="alert" /></span>
              <span className="work-list-copy">
                <span className="work-list-heading"><strong>{rent.period}</strong></span>
                <small>{lease.tenant_name} · échéance {formatDate(rent.due_date)} · attendu {money(rent.amount_due)}</small>
              </span>
              <span className="work-list-value"><strong>Loyer à renseigner</strong></span>
              <span className="row-actions">
                <button
                  className="secondary-button small-button missing-payslip-create"
                  type="button"
                  aria-label={`Marquer le loyer de ${formatMonth(rent.period)} comme encaissé`}
                  disabled={quickPay.isPending}
                  onClick={() => quickPay.mutate(rent)}
                >
                  <Icon name="check" /> Encaissé
                </button>
                {editButton(rent)}
              </span>
            </article>
          )
        }
        const status = rentStatusLabels[rent.status]
        const key = `payment-${rent.payment_id}`
        return (
          <article className="work-payslip-card" key={rent.period}>
            <span className="work-list-icon"><Icon name="receipt" /></span>
            <span className="work-list-copy">
              <span className="work-list-heading">
                <strong>{rent.period}</strong>
                <StatusBadge tone={status.tone}>{status.label}</StatusBadge>
              </span>
              <small>
                {lease.tenant_name} · échéance {formatDate(rent.due_date)}
                {rent.received_on ? ` · reçu le ${formatDate(rent.received_on)}` : ''}
              </small>
              {rent.notes && <small>{rent.notes}</small>}
            </span>
            <span className="work-list-value">
              <strong>{money(rent.payment_id === null ? rent.amount_due : rent.amount_received)}</strong>
              <small>{rent.payment_id === null ? 'attendu' : `sur ${money(rent.amount_due)}`}</small>
            </span>
            <span className="row-actions">
              {rent.payment_id !== null && (
                <AttachmentToggle
                  count={rent.attachment_count}
                  expanded={expandedAttachments === key}
                  onToggle={() => toggleAttachments(key)}
                />
              )}
              {editButton(rent)}
              {rent.payment_id !== null && (
                <button
                  className="icon-action destructive-button"
                  type="button"
                  aria-label={`Annuler l'encaissement de ${formatMonth(rent.period)}`}
                  onClick={() => {
                    if (window.confirm(`Annuler l'encaissement de ${formatMonth(rent.period)} et ses pièces jointes ?`)) {
                      removePayment.mutate(rent)
                    }
                  }}
                >
                  <Icon name="trash" />
                </button>
              )}
            </span>
            {rent.payment_id !== null && expandedAttachments === key && (
              <div className="entity-attachment-panel">
                <AttachmentManager owner={{ kind: 'rental-payment', paymentId: rent.payment_id }} readOnly={false} />
              </div>
            )}
          </article>
        )
      })}
      {paymentModal && (
        <PaymentFormModal
          lease={lease}
          rent={paymentModal}
          onClose={() => setPaymentModal(null)}
          onSuccess={async () => {
            setPaymentModal(null)
            await onChanged()
          }}
        />
      )}
    </div>
  )
}

function RecurringLinkField({
  label,
  hint,
  name,
  series,
  accounts,
  currentSeriesId,
}: {
  label: string
  hint: string
  name: string
  series: RecurringSeries[]
  accounts: Account[]
  currentSeriesId: number | null | undefined
}) {
  const [choice, setChoice] = useState(currentSeriesId ? String(currentSeriesId) : '')
  const writableAccounts = accounts.filter((account) => !account.archived)
  return (
    <>
      <Field label={label} hint={hint}>
        <FormSelect name={name} value={choice} onChange={(event) => setChoice(event.target.value)}>
          <option value="">Aucune série liée</option>
          {!currentSeriesId && writableAccounts.length > 0 && (
            <option value="create">Créer une série dans le budget…</option>
          )}
          {series.map((item) => (
            <option key={item.id} value={item.id}>{item.label}</option>
          ))}
        </FormSelect>
      </Field>
      {choice === 'create' && (
        <Field label="Compte de la nouvelle série">
          <FormSelect name={`${name}_account`} required defaultValue={writableAccounts[0]?.id}>
            {writableAccounts.map((account) => (
              <option key={account.id} value={account.id}>{account.name}</option>
            ))}
          </FormSelect>
        </Field>
      )}
    </>
  )
}

function readRecurringChoice(form: FormData, name: string): RecurringChoice {
  const value = String(form.get(name) ?? '')
  if (value === 'create') {
    return { seriesId: null, accountId: Number(form.get(`${name}_account`)) }
  }
  return { seriesId: value ? Number(value) : null, accountId: null }
}

function seriesOfTypes(series: RecurringSeries[], types: RecurringType[], currentId?: number | null) {
  return series.filter((item) => types.includes(item.recurring_type) || item.id === currentId)
}

function LeaseFormModal({
  lease,
  assets,
  defaultAssetId,
  recurringSeries,
  accounts,
  onClose,
  onSuccess,
}: {
  lease?: RentalLease
  assets: RealEstateAsset[]
  defaultAssetId?: number
  recurringSeries: RecurringSeries[]
  accounts: Account[]
  onClose: () => void
  onSuccess: () => void
}) {
  const [error, setError] = useState<string | null>(null)
  const formId = lease ? `rental-lease-${lease.id}` : 'rental-lease-create'
  const mutation = useMutation({
    mutationFn: (data: Record<string, unknown>) =>
      lease ? apiPatch<RentalLease>(`/rental/leases/${lease.id}`, data) : apiPost<RentalLease>('/rental/leases', data),
    onSuccess,
    onError: (err) => setError(errorMessage(err)),
  })
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError(null)
    const form = new FormData(event.currentTarget)
    const link = readRecurringChoice(form, 'recurring')
    const endMonth = String(form.get('end_date') || '')
    mutation.mutate({
      ...(lease ? {} : { asset_id: Number(form.get('asset_id')) }),
      tenant_name: String(form.get('tenant_name') || ''),
      start_date: monthBoundaryDate(String(form.get('start_date') || '')),
      end_date: endMonth ? monthBoundaryDate(endMonth, 'end') : null,
      rent_amount: String(form.get('rent_amount') || '0'),
      charges_amount: String(form.get('charges_amount') || '0'),
      deposit_amount: String(form.get('deposit_amount') || '0'),
      payment_day: Number(form.get('payment_day') || 1),
      furnished: form.get('furnished') === 'true',
      recurring_series_id: link.seriesId,
      ...(link.accountId ? { recurring_account_id: link.accountId } : {}),
      notes: form.get('notes') ? String(form.get('notes')) : null,
    })
  }
  return (
    <Modal
      title={lease ? 'Modifier le bail' : 'Nouveau bail'}
      description="Le loyer encaissé alimente le budget via sa série récurrente de revenu ; un changement de montant met la série à jour."
      onClose={onClose}
      actions={(
        <>
          <button className="text-button" type="button" onClick={onClose}>Annuler</button>
          <button className="primary-button" type="submit" form={formId} disabled={mutation.isPending}>
            {mutation.isPending ? 'Enregistrement…' : 'Enregistrer'}
          </button>
        </>
      )}
    >
      <form className="modal-form work-modal-form" id={formId} onSubmit={submit}>
        {error && <p className="form-error work-modal-wide">{error}</p>}
        <div className="work-form-grid">
          <Field label="Bien">
            <FormSelect name="asset_id" defaultValue={lease?.asset_id ?? defaultAssetId ?? assets[0]?.id} disabled={Boolean(lease)} required>
              {assets.map((asset) => (
                <option key={asset.id} value={asset.id}>{asset.name}</option>
              ))}
            </FormSelect>
          </Field>
          <Field label="Locataire">
            <FormInput name="tenant_name" defaultValue={lease?.tenant_name ?? ''} required maxLength={120} />
          </Field>
        </div>
        <div className="work-form-grid">
          <Field label="Mois d'entrée">
            <DatePicker name="start_date" defaultValue={monthInputValue(lease?.start_date)} required />
          </Field>
          <Field label="Mois de sortie (facultatif)">
            <DatePicker name="end_date" defaultValue={monthInputValue(lease?.end_date)} />
          </Field>
        </div>
        <div className="work-form-grid work-form-grid-three">
          <Field label="Loyer hors charges (€)">
            <FormInput type="number" step="0.01" min="0" name="rent_amount" defaultValue={lease?.rent_amount ?? ''} required />
          </Field>
          <Field label="Provision sur charges (€)">
            <FormInput type="number" step="0.01" min="0" name="charges_amount" defaultValue={lease?.charges_amount ?? '0.00'} />
          </Field>
          <Field label="Dépôt de garantie (€)">
            <FormInput type="number" step="0.01" min="0" name="deposit_amount" defaultValue={lease?.deposit_amount ?? '0.00'} />
          </Field>
        </div>
        <div className="work-form-grid">
          <Field label="Jour d'échéance">
            <FormInput type="number" min={1} max={31} name="payment_day" defaultValue={lease?.payment_day ?? 5} />
          </Field>
          <Field label="Type de location">
            <FormSelect name="furnished" defaultValue={lease?.furnished ? 'true' : 'false'}>
              <option value="false">Location nue</option>
              <option value="true">Location meublée</option>
            </FormSelect>
          </Field>
        </div>
        <RecurringLinkField
          label="Revenu récurrent lié"
          hint="La série du budget reste la source des revenus prévus."
          name="recurring"
          series={seriesOfTypes(recurringSeries, ['rental_income', 'salary'], lease?.recurring_series_id)}
          accounts={accounts}
          currentSeriesId={lease?.recurring_series_id}
        />
        <Field label="Notes">
          <FormTextarea name="notes" rows={2} defaultValue={lease?.notes ?? ''} placeholder="Garant, révision IRL, état des lieux…" />
        </Field>
      </form>
    </Modal>
  )
}

function PaymentFormModal({
  lease,
  rent,
  onClose,
  onSuccess,
}: {
  lease: RentalLease
  rent: RentalRentPeriod
  onClose: () => void
  onSuccess: () => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [attachment, setAttachment] = useState<File | null>(null)
  const formId = `rental-payment-${lease.id}-${rent.period}`
  const mutation = useMutation({
    mutationFn: async (data: Record<string, unknown>) => {
      const payment = await apiPut<RentalPayment>(`/rental/leases/${lease.id}/payments`, data)
      if (attachment) await uploadOwnerAttachment({ kind: 'rental-payment', paymentId: payment.id }, attachment)
      return payment
    },
    onSuccess,
    onError: (err) => setError(errorMessage(err)),
  })
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError(null)
    const form = new FormData(event.currentTarget)
    mutation.mutate({
      period: rent.period,
      amount_received: String(form.get('amount_received') || '0'),
      received_on: form.get('received_on') ? String(form.get('received_on')) : null,
      notes: form.get('notes') ? String(form.get('notes')) : null,
    })
  }
  return (
    <Modal
      title={`Loyer de ${formatMonth(rent.period)}`}
      description={`${lease.tenant_name} · attendu ${money(rent.amount_due)}`}
      onClose={onClose}
      actions={(
        <>
          <button className="text-button" type="button" onClick={onClose}>Annuler</button>
          <button className="primary-button" type="submit" form={formId} disabled={mutation.isPending}>
            {mutation.isPending ? 'Enregistrement…' : 'Enregistrer'}
          </button>
        </>
      )}
    >
      <form className="modal-form work-modal-form" id={formId} onSubmit={submit}>
        {error && <p className="form-error work-modal-wide">{error}</p>}
        <div className="work-form-grid">
          <Field label="Montant reçu (€)" hint="Avant déduction des honoraires de gestion, comptés à part.">
            <FormInput
              type="number"
              step="0.01"
              min="0"
              name="amount_received"
              defaultValue={rent.payment_id !== null ? rent.amount_received : rent.amount_due}
              required
            />
          </Field>
          <Field label="Date de réception">
            <FormInput type="date" name="received_on" defaultValue={rent.received_on ?? localDateInputValue()} />
          </Field>
        </div>
        <Field label="Notes">
          <FormTextarea name="notes" rows={2} defaultValue={rent.notes ?? ''} />
        </Field>
        <div className="modal-attachment-field work-modal-wide">
          {rent.payment_id !== null ? (
            <AttachmentManager owner={{ kind: 'rental-payment', paymentId: rent.payment_id }} readOnly={false} />
          ) : (
            <AttachmentPicker file={attachment} onChange={setAttachment} disabled={mutation.isPending} />
          )}
        </div>
      </form>
    </Modal>
  )
}

function ChargeFormModal({
  charge,
  defaultKind = 'condo_fees',
  leases,
  assets,
  defaultAssetId,
  recurringSeries,
  accounts,
  onClose,
  onSuccess,
}: {
  charge?: RentalCharge
  defaultKind?: RentalChargeKind
  leases: RentalLease[]
  assets: RealEstateAsset[]
  defaultAssetId?: number
  recurringSeries: RecurringSeries[]
  accounts: Account[]
  onClose: () => void
  onSuccess: () => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [kind, setKind] = useState<RentalChargeKind>(charge?.kind ?? defaultKind)
  const [assetId, setAssetId] = useState(charge?.asset_id ?? defaultAssetId ?? assets[0]?.id)
  const [feeMode, setFeeMode] = useState<'amount' | 'rate'>(charge?.fee_rate ? 'rate' : 'amount')
  const [feeRate, setFeeRate] = useState(charge?.fee_rate ?? '')
  const [feeVatRate, setFeeVatRate] = useState(charge?.fee_vat_rate ?? '20')
  const isManagement = kind === 'management'
  const usesRate = isManagement && feeMode === 'rate'
  const monthlyRents = leases
    .filter((lease) => lease.active && lease.asset_id === assetId)
    .reduce((total, lease) => total + Number(lease.monthly_total), 0)
  const feeBeforeTax = roundCents(monthlyRents * Number(feeRate) / 100)
  const feeVat = roundCents(feeBeforeTax * Number(feeVatRate) / 100)
  const formId = charge ? `rental-charge-${charge.id}` : 'rental-charge-create'
  const mutation = useMutation({
    mutationFn: (data: Record<string, unknown>) =>
      charge ? apiPatch<RentalCharge>(`/rental/charges/${charge.id}`, data) : apiPost<RentalCharge>('/rental/charges', data),
    onSuccess,
    onError: (err) => setError(errorMessage(err)),
  })
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError(null)
    const form = new FormData(event.currentTarget)
    const link = readRecurringChoice(form, 'recurring')
    const endMonth = String(form.get('end_date') || '')
    mutation.mutate({
      ...(charge ? {} : { asset_id: Number(form.get('asset_id')) }),
      kind,
      label: String(form.get('label') || ''),
      provider: form.get('provider') ? String(form.get('provider')) : null,
      ...(usesRate
        ? { fee_rate: feeRate, fee_vat_rate: feeVatRate || '0', frequency: 'monthly' }
        : {
          amount: String(form.get('amount') || '0'),
          fee_rate: null,
          fee_vat_rate: null,
          frequency: String(form.get('frequency') || 'quarterly'),
        }),
      start_date: monthBoundaryDate(String(form.get('start_date') || '')),
      end_date: endMonth ? monthBoundaryDate(endMonth, 'end') : null,
      statement_expected: form.get('statement_expected') === 'true',
      recurring_series_id: link.seriesId,
      ...(link.accountId ? { recurring_account_id: link.accountId } : {}),
      notes: form.get('notes') ? String(form.get('notes')) : null,
    })
  }
  const expectsStatementByDefault = charge?.statement_expected ?? kind === 'condo_fees'
  return (
    <Modal
      title={
        isManagement
          ? charge ? 'Modifier les honoraires de gestion' : 'Nouveaux honoraires de gestion'
          : charge ? 'Modifier la charge' : 'Nouvelle charge du bien'
      }
      description={`${
        isManagement
          ? 'Montant facturé par la société qui gère le bien, déduit du revenu net.'
          : 'Charges de copropriété, assurance, taxe…'
      } La série du budget liée est mise à jour avec le montant et la fréquence.`}
      onClose={onClose}
      actions={(
        <>
          <button className="text-button" type="button" onClick={onClose}>Annuler</button>
          <button className="primary-button" type="submit" form={formId} disabled={mutation.isPending}>
            {mutation.isPending ? 'Enregistrement…' : 'Enregistrer'}
          </button>
        </>
      )}
    >
      <form className="modal-form work-modal-form" id={formId} onSubmit={submit}>
        {error && <p className="form-error work-modal-wide">{error}</p>}
        <div className="work-form-grid">
          <Field label="Bien">
            <FormSelect
              name="asset_id"
              value={assetId}
              onChange={(event) => setAssetId(Number(event.target.value))}
              disabled={Boolean(charge)}
              required
            >
              {assets.map((asset) => (
                <option key={asset.id} value={asset.id}>{asset.name}</option>
              ))}
            </FormSelect>
          </Field>
          <Field label="Type">
            <FormSelect value={kind} onChange={(event) => setKind(event.target.value as RentalChargeKind)}>
              {Object.entries(chargeKindLabels).map(([value, label]) => (
                <option key={value} value={value}>{label}</option>
              ))}
            </FormSelect>
          </Field>
        </div>
        <div className="work-form-grid">
          <Field label="Libellé">
            <FormInput
              name="label"
              key={kind}
              defaultValue={charge?.label ?? chargeKindLabels[kind]}
              required
              maxLength={120}
            />
          </Field>
          <Field label={isManagement ? 'Société de gestion' : kind === 'insurance' ? 'Assureur' : 'Syndic / prestataire'}>
            <FormInput name="provider" defaultValue={charge?.provider ?? ''} required={isManagement} maxLength={120} />
          </Field>
        </div>
        {isManagement && (
          <Field
            label="Mode de calcul"
            hint={usesRate
              ? `Pourcentage du loyer et des provisions encaissés chaque mois.${monthlyRents > 0 && Number(feeRate) > 0
                ? ` Sur ${money(monthlyRents)} : ${money(feeBeforeTax)} HT + ${money(feeVat)} de TVA = ${money(feeBeforeTax + feeVat)} TTC.`
                : ''}`
              : 'Même montant à chaque échéance, TVA comprise.'}
          >
            <FormSelect value={feeMode} onChange={(event) => setFeeMode(event.target.value as 'amount' | 'rate')}>
              <option value="amount">Montant fixe (€)</option>
              <option value="rate">Pourcentage des loyers (%)</option>
            </FormSelect>
          </Field>
        )}
        <div className="work-form-grid work-form-grid-three">
          {usesRate ? (
            <>
              <Field label="Taux HT (%)">
                <FormInput
                  type="number"
                  step="0.01"
                  min="0.01"
                  max="100"
                  value={feeRate}
                  onChange={(event) => setFeeRate(event.target.value)}
                  required
                />
              </Field>
              <Field label="TVA (%)">
                <FormInput
                  type="number"
                  step="0.01"
                  min="0"
                  max="100"
                  value={feeVatRate}
                  onChange={(event) => setFeeVatRate(event.target.value)}
                  required
                />
              </Field>
            </>
          ) : (
            <>
              <Field label={isManagement ? 'Honoraires TTC par échéance (€)' : 'Montant par échéance (€)'}>
                <FormInput type="number" step="0.01" min="0" name="amount" defaultValue={charge?.amount ?? ''} required />
              </Field>
              <Field label="Fréquence">
                <FormSelect name="frequency" key={kind} defaultValue={charge?.frequency ?? (isManagement ? 'monthly' : 'quarterly')}>
                  <option value="monthly">Mensuelle</option>
                  <option value="quarterly">Trimestrielle</option>
                  <option value="yearly">Annuelle</option>
                </FormSelect>
              </Field>
            </>
          )}
          <Field label="Décompte attendu">
            <FormSelect name="statement_expected" key={kind} defaultValue={expectsStatementByDefault ? 'true' : 'false'}>
              <option value="true">Oui</option>
              <option value="false">Non</option>
            </FormSelect>
          </Field>
        </div>
        <div className="work-form-grid">
          <Field label="Première échéance">
            <DatePicker name="start_date" defaultValue={monthInputValue(charge?.start_date)} required />
          </Field>
          <Field label="Fin (facultatif)">
            <DatePicker name="end_date" defaultValue={monthInputValue(charge?.end_date)} />
          </Field>
        </div>
        <RecurringLinkField
          label="Dépense récurrente liée"
          hint="Rattache la charge ou le contrat d'assurance à sa série du budget."
          name="recurring"
          series={seriesOfTypes(
            recurringSeries,
            ['rental_charge', 'home_insurance', 'tax', 'other', 'uncategorized'],
            charge?.recurring_series_id,
          )}
          accounts={accounts}
          currentSeriesId={charge?.recurring_series_id}
        />
        <Field label="Notes">
          <FormTextarea name="notes" rows={2} defaultValue={charge?.notes ?? ''} placeholder="N° de contrat, lot, tantièmes…" />
        </Field>
      </form>
    </Modal>
  )
}

function StatementFormModal({
  statement,
  presetCharge,
  presetPeriod,
  assets,
  defaultAssetId,
  charges,
  onClose,
  onSuccess,
}: {
  statement?: RentalChargeStatement
  presetCharge?: RentalCharge
  presetPeriod?: string
  assets: RealEstateAsset[]
  defaultAssetId?: number
  charges: RentalCharge[]
  onClose: () => void
  onSuccess: () => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [attachment, setAttachment] = useState<File | null>(null)
  const initialCharge = statement
    ? charges.find((charge) => charge.id === statement.charge_id)
    : presetCharge
  const [assetId, setAssetId] = useState(statement?.asset_id ?? initialCharge?.asset_id ?? defaultAssetId ?? assets[0]?.id)
  const formId = statement ? `rental-statement-${statement.id}` : 'rental-statement-create'
  const mutation = useMutation({
    mutationFn: async (data: Record<string, unknown>) => {
      const saved = statement
        ? await apiPatch<RentalChargeStatement>(`/rental/statements/${statement.id}`, data)
        : await apiPost<RentalChargeStatement>('/rental/statements', data)
      if (!statement && attachment) {
        await uploadOwnerAttachment({ kind: 'rental-statement', statementId: saved.id }, attachment)
      }
      return saved
    },
    onSuccess,
    onError: (err) => setError(errorMessage(err)),
  })
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError(null)
    const form = new FormData(event.currentTarget)
    mutation.mutate({
      ...(statement ? {} : { asset_id: assetId }),
      charge_id: form.get('charge_id') ? Number(form.get('charge_id')) : null,
      period: String(form.get('period') || ''),
      amount: String(form.get('amount') || '0'),
      recoverable_amount: String(form.get('recoverable_amount') || '0'),
      notes: form.get('notes') ? String(form.get('notes')) : null,
    })
  }
  const assetCharges = charges.filter((charge) => charge.asset_id === assetId)
  const owner: AttachmentOwner | null = statement ? { kind: 'rental-statement', statementId: statement.id } : null
  return (
    <Modal
      title={statement ? 'Modifier le décompte' : 'Nouveau décompte de charges'}
      description="Montant réel de la période et part récupérable auprès du locataire, avec le PDF du syndic."
      onClose={onClose}
      actions={(
        <>
          <button className="text-button" type="button" onClick={onClose}>Annuler</button>
          <button className="primary-button" type="submit" form={formId} disabled={mutation.isPending}>
            {mutation.isPending ? 'Enregistrement…' : 'Enregistrer'}
          </button>
        </>
      )}
    >
      <form className="modal-form work-modal-form" id={formId} onSubmit={submit}>
        {error && <p className="form-error work-modal-wide">{error}</p>}
        <div className="work-form-grid">
          <Field label="Bien">
            <FormSelect
              value={assetId}
              disabled={Boolean(statement)}
              onChange={(event) => setAssetId(Number(event.target.value))}
            >
              {assets.map((asset) => (
                <option key={asset.id} value={asset.id}>{asset.name}</option>
              ))}
            </FormSelect>
          </Field>
          <Field label="Charge concernée">
            <FormSelect name="charge_id" key={assetId} defaultValue={initialCharge?.id ?? ''}>
              <option value="">Décompte libre</option>
              {assetCharges.map((charge) => (
                <option key={charge.id} value={charge.id}>{charge.label}</option>
              ))}
            </FormSelect>
          </Field>
        </div>
        <div className="work-form-grid work-form-grid-three">
          <Field label="Début de période">
            <DatePicker name="period" defaultValue={statement?.period ?? presetPeriod ?? ''} required />
          </Field>
          <Field label="Montant réel (€)">
            <FormInput type="number" step="0.01" min="0" name="amount" defaultValue={statement?.amount ?? initialCharge?.amount ?? ''} required />
          </Field>
          <Field label="Dont récupérable (€)">
            <FormInput type="number" step="0.01" min="0" name="recoverable_amount" defaultValue={statement?.recoverable_amount ?? '0.00'} />
          </Field>
        </div>
        <Field label="Notes">
          <FormTextarea name="notes" rows={2} defaultValue={statement?.notes ?? ''} />
        </Field>
        <div className="modal-attachment-field work-modal-wide">
          {owner ? (
            <AttachmentManager owner={owner} readOnly={false} />
          ) : (
            <AttachmentPicker file={attachment} onChange={setAttachment} disabled={mutation.isPending} />
          )}
        </div>
      </form>
    </Modal>
  )
}

function ExpenseFormModal({
  expense,
  assets,
  defaultAssetId,
  onClose,
  onSuccess,
}: {
  expense?: RentalExpense
  assets: RealEstateAsset[]
  defaultAssetId?: number
  onClose: () => void
  onSuccess: () => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [attachment, setAttachment] = useState<File | null>(null)
  const formId = expense ? `rental-expense-${expense.id}` : 'rental-expense-create'
  const mutation = useMutation({
    mutationFn: async (data: Record<string, unknown>) => {
      const saved = expense
        ? await apiPatch<RentalExpense>(`/rental/expenses/${expense.id}`, data)
        : await apiPost<RentalExpense>('/rental/expenses', data)
      if (!expense && attachment) {
        await uploadOwnerAttachment({ kind: 'rental-expense', expenseId: saved.id }, attachment)
      }
      return saved
    },
    onSuccess,
    onError: (err) => setError(errorMessage(err)),
  })
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    setError(null)
    const form = new FormData(event.currentTarget)
    mutation.mutate({
      ...(expense ? {} : { asset_id: Number(form.get('asset_id')) }),
      spent_on: String(form.get('spent_on') || ''),
      kind: String(form.get('kind') || 'works'),
      label: String(form.get('label') || ''),
      amount: String(form.get('amount') || '0'),
      notes: form.get('notes') ? String(form.get('notes')) : null,
    })
  }
  return (
    <Modal
      title={expense ? 'Modifier le frais' : 'Nouveau frais exceptionnel'}
      description="Dépense ponctuelle du bien, hors budget récurrent, avec sa facture."
      onClose={onClose}
      actions={(
        <>
          <button className="text-button" type="button" onClick={onClose}>Annuler</button>
          <button className="primary-button" type="submit" form={formId} disabled={mutation.isPending}>
            {mutation.isPending ? 'Enregistrement…' : 'Enregistrer'}
          </button>
        </>
      )}
    >
      <form className="modal-form work-modal-form" id={formId} onSubmit={submit}>
        {error && <p className="form-error work-modal-wide">{error}</p>}
        <div className="work-form-grid">
          <Field label="Bien">
            <FormSelect name="asset_id" defaultValue={expense?.asset_id ?? defaultAssetId ?? assets[0]?.id} disabled={Boolean(expense)} required>
              {assets.map((asset) => (
                <option key={asset.id} value={asset.id}>{asset.name}</option>
              ))}
            </FormSelect>
          </Field>
          <Field label="Type">
            <FormSelect name="kind" defaultValue={expense?.kind ?? 'works'}>
              {Object.entries(expenseKindLabels).map(([value, label]) => (
                <option key={value} value={value}>{label}</option>
              ))}
            </FormSelect>
          </Field>
        </div>
        <Field label="Libellé">
          <FormInput name="label" defaultValue={expense?.label ?? ''} required maxLength={200} />
        </Field>
        <div className="work-form-grid">
          <Field label="Date">
            <FormInput type="date" name="spent_on" defaultValue={expense?.spent_on ?? localDateInputValue()} required />
          </Field>
          <Field label="Montant (€)">
            <FormInput type="number" step="0.01" min="0" name="amount" defaultValue={expense?.amount ?? ''} required />
          </Field>
        </div>
        <Field label="Notes">
          <FormTextarea name="notes" rows={2} defaultValue={expense?.notes ?? ''} />
        </Field>
        <div className="modal-attachment-field work-modal-wide">
          {expense ? (
            <AttachmentManager owner={{ kind: 'rental-expense', expenseId: expense.id }} readOnly={false} />
          ) : (
            <AttachmentPicker file={attachment} onChange={setAttachment} disabled={mutation.isPending} />
          )}
        </div>
      </form>
    </Modal>
  )
}

function periodLabel(period: string, frequency: RentalFrequency): string {
  if (frequency === 'quarterly') {
    const [year, month] = period.split('-').map(Number)
    const quarterStart = Math.floor((month - 1) / 3) + 1
    if ((month - 1) % 3 === 0) return `T${quarterStart} ${year}`
  }
  if (frequency === 'yearly') return `Année depuis ${formatMonth(period)}`
  return formatMonth(period)
}
