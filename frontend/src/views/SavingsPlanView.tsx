import { type FormEvent, type ReactNode, useId, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { supportsHoldings } from '../accountCapabilities'
import { apiDelete, apiGet, apiPatch, apiPost } from '../api/client'
import type {
  Account,
  Holding,
  SavingsPlanAccount,
  SavingsPlanDecision,
  SavingsPlanPerformance,
  SavingsPlanStep,
  SavingsPlanStepStatus,
} from '../api/types'
import type { Route } from '../routing'
import {
  EmptyState,
  Field,
  FormInput,
  FormSelect,
  FormTextarea,
  Icon,
  MetricCard,
  Modal,
  Panel,
  ProgressBar,
  StatusBadge,
  errorMessage,
  formatDate,
  localDateInputValue,
  maskNumericValue,
  money,
  signedMoney,
} from '../ui'

const STALE_PRICE_DAYS = 30

const stepStatuses: Record<SavingsPlanStepStatus, { label: string; tone: 'neutral' | 'primary' | 'positive' }> = {
  todo: { label: 'À faire', tone: 'neutral' },
  in_progress: { label: 'En cours', tone: 'primary' },
  done: { label: 'Terminée', tone: 'positive' },
}

type OpenModal =
  | { kind: 'step'; item?: SavingsPlanStep }
  | { kind: 'decision'; item?: SavingsPlanDecision }
  | { kind: 'account'; item?: SavingsPlanAccount }

const toneOf = (value: string | undefined) => {
  const amount = Number(value ?? 0)
  return amount > 0 ? 'positive' : amount < 0 ? 'negative' : undefined
}

const signedPercent = (value: string | null | undefined) => {
  if (value === null || value === undefined) return '—'
  const rate = Number(value)
  const sign = rate > 0 ? '+' : rate < 0 ? '−' : ''
  return maskNumericValue(
    `${sign}${Math.abs(rate).toLocaleString('fr-FR', { maximumFractionDigits: 2 })} %`,
  )
}

const daysSince = (value: string) =>
  Math.round((Date.parse(localDateInputValue()) - Date.parse(value)) / 86_400_000)

export function SavingsPlanView({
  accounts,
  navigate,
  profileId,
}: {
  accounts: Account[]
  navigate: (route: Route) => void
  profileId: number
}) {
  const queryClient = useQueryClient()
  const [modal, setModal] = useState<OpenModal | null>(null)

  const steps = useQuery({
    queryKey: ['savings-plan', 'steps', profileId],
    queryFn: () => apiGet<SavingsPlanStep[]>('/savings-plan/steps'),
  })
  const decisions = useQuery({
    queryKey: ['savings-plan', 'decisions', profileId],
    queryFn: () => apiGet<SavingsPlanDecision[]>('/savings-plan/decisions'),
  })
  const performance = useQuery({
    queryKey: ['savings-plan', 'performance', profileId],
    queryFn: () => apiGet<SavingsPlanPerformance>('/savings-plan/performance'),
    // Prices and operations are edited in other views.
    refetchOnMount: 'always',
  })

  const refresh = () => queryClient.invalidateQueries({ queryKey: ['savings-plan'] })
  const closeAfterSave = async () => {
    setModal(null)
    await refresh()
  }
  const deleteMutation = useMutation({
    mutationFn: (path: string) => apiDelete(path),
    onSuccess: refresh,
  })
  const statusMutation = useMutation({
    mutationFn: (step: SavingsPlanStep) => apiPatch(`/savings-plan/steps/${step.id}`, {
      status: step.status === 'done' ? (Number(step.done_amount) > 0 ? 'in_progress' : 'todo') : 'done',
    }),
    onSuccess: refresh,
  })

  const remove = (path: string, question: string) => {
    if (window.confirm(question)) deleteMutation.mutate(path)
  }

  const loadError = [steps.error, decisions.error, performance.error].find(Boolean)
  const actionError = deleteMutation.error ?? statusMutation.error
  const followed = performance.data?.accounts ?? []
  const followedIds = new Set(followed.map((item) => item.account_id))
  const followable = accounts.filter(
    (account) => !account.archived && supportsHoldings(account.type) && !followedIds.has(account.id),
  )
  const stepItems = steps.data ?? []
  const doneCount = stepItems.filter((step) => step.status === 'done').length
  const lateCount = stepItems.filter(isLate).length
  const aheadOfReference = Number(performance.data?.gain ?? 0) - Number(performance.data?.reference_gain ?? 0)

  return (
    <div className="view-stack">
      {loadError && (
        <div className="error-banner" role="alert">
          Impossible de charger le plan d'épargne : {errorMessage(loadError)}
        </div>
      )}
      {actionError && (
        <div className="error-banner" role="alert">{errorMessage(actionError)}</div>
      )}

      <section className="metric-grid metric-grid-three">
        <MetricCard
          label="Gain depuis le départ"
          value={followed.length > 0 ? signedMoney(performance.data?.gain ?? 0) : '—'}
          detail={followed.length > 0
            ? `${signedPercent(performance.data?.return_rate)} · versements exclus`
            : 'Aucun compte suivi'}
          icon="trend"
          tone={toneOf(performance.data?.gain)}
        />
        <MetricCard
          label="Écart avec le livret"
          value={followed.length > 0 ? signedMoney(aheadOfReference) : '—'}
          detail={followed.length > 0
            ? `Un livret aurait rapporté ${money(performance.data?.reference_gain)}`
            : 'Comparaison au même argent placé sur livret'}
          icon="target"
          tone={followed.length > 0 ? toneOf(String(aheadOfReference)) : undefined}
        />
        <MetricCard
          label="Étapes terminées"
          value={steps.data ? `${doneCount} / ${stepItems.length}` : '—'}
          detail={lateCount > 0 ? `${lateCount} en retard` : 'Aucun retard'}
          icon="check"
        />
      </section>

      <Panel
        title="Étapes"
        subtitle="Ce qu'il reste à faire et où vous en êtes"
        className="work-action-panel"
        action={(
          <button className="primary-button" type="button" onClick={() => setModal({ kind: 'step' })}>
            <Icon name="plus" /> Ajouter une étape
          </button>
        )}
      >
        {stepItems.length > 0 ? (
          <div className="work-contract-list">
            {stepItems.map((step) => (
              <StepCard
                key={step.id}
                step={step}
                busy={statusMutation.isPending}
                onToggle={() => statusMutation.mutate(step)}
                onEdit={() => setModal({ kind: 'step', item: step })}
                onDelete={() => remove(`/savings-plan/steps/${step.id}`, `Supprimer l'étape « ${step.title} » ?`)}
              />
            ))}
          </div>
        ) : steps.isSuccess && (
          <EmptyState
            icon="target"
            title="Aucune étape"
            text="Ajoutez une première étape, avec un montant visé si vous voulez suivre sa progression."
          />
        )}
      </Panel>

      <Panel
        title="Rentabilité"
        subtitle="Gain = valeur actuelle − valeur de départ − achats nets depuis"
        className="work-action-panel"
        action={followable.length > 0 && (
          <button className="primary-button" type="button" onClick={() => setModal({ kind: 'account' })}>
            <Icon name="plus" /> Suivre un compte
          </button>
        )}
      >
        {followed.length > 0 ? (
          <>
            <div className="work-contract-list">
              {followed.map((item) => (
                <PerformanceCard
                  key={item.id}
                  item={item}
                  onOpen={() => navigate({ name: 'account', accountId: item.account_id })}
                  onEdit={() => setModal({ kind: 'account', item })}
                  onDelete={() => remove(
                    `/savings-plan/accounts/${item.id}`,
                    `Ne plus suivre ${item.account_name} ? Le compte et ses opérations sont conservés.`,
                  )}
                />
              ))}
            </div>
            <p className="savings-plan-note">
              Calculé avec les cours et opérations saisis dans Patrimoine. Les espèces en attente, les
              dividendes versés en espèces et les frais ne sont pas comptés. La performance n'est pas annualisée.
            </p>
          </>
        ) : performance.isSuccess && (
          <EmptyState
            icon="trend"
            title="Aucun compte suivi"
            text={followable.length > 0
              ? "Suivez un compte de placement pour séparer ce que vous versez de ce qu'il rapporte."
              : 'Ajoutez un compte de placement et ses actifs dans Patrimoine pour mesurer sa rentabilité.'}
            action={followable.length === 0 && (
              <button
                className="primary-button"
                type="button"
                onClick={() => navigate({ name: 'wealth', tab: 'holdings' })}
              >
                <Icon name="holdings" /> Ouvrir les actifs
              </button>
            )}
          />
        )}
      </Panel>

      <Panel
        title="Journal des décisions"
        subtitle="Pourquoi vous avez choisi, et ce qui vous ferait changer d'avis"
        className="work-action-panel"
        action={(
          <button className="primary-button" type="button" onClick={() => setModal({ kind: 'decision' })}>
            <Icon name="plus" /> Noter une décision
          </button>
        )}
      >
        {(decisions.data ?? []).length > 0 ? (
          <div className="work-contract-list">
            {(decisions.data ?? []).map((decision) => (
              <article className="work-contract-card savings-plan-card" key={decision.id}>
                <span className="work-list-icon"><Icon name="edit" /></span>
                <span className="work-list-copy">
                  <span className="work-list-heading"><strong>{decision.title}</strong></span>
                  <small>{formatDate(decision.decided_on)}</small>
                  {decision.reason && <small>{decision.reason}</small>}
                  {decision.review_condition && <small>À revoir si : {decision.review_condition}</small>}
                </span>
                <RowActions
                  label={decision.title}
                  onEdit={() => setModal({ kind: 'decision', item: decision })}
                  onDelete={() => remove(
                    `/savings-plan/decisions/${decision.id}`,
                    `Supprimer la décision « ${decision.title} » ?`,
                  )}
                />
              </article>
            ))}
          </div>
        ) : decisions.isSuccess && (
          <EmptyState
            icon="edit"
            title="Journal vide"
            text="Notez vos choix au moment où vous les faites : ils seront plus faciles à réexaminer."
          />
        )}
      </Panel>

      {modal?.kind === 'step' && (
        <StepFormModal step={modal.item} onClose={() => setModal(null)} onSuccess={closeAfterSave} />
      )}
      {modal?.kind === 'decision' && (
        <DecisionFormModal decision={modal.item} onClose={() => setModal(null)} onSuccess={closeAfterSave} />
      )}
      {modal?.kind === 'account' && (
        <AccountFormModal
          item={modal.item}
          accounts={followable}
          defaultRate={followed[0]?.reference_rate ?? '1.7'}
          onClose={() => setModal(null)}
          onSuccess={closeAfterSave}
        />
      )}
    </div>
  )
}

function isLate(step: SavingsPlanStep): boolean {
  return step.status !== 'done' && step.due_date !== null && step.due_date < localDateInputValue()
}

function RowActions({ label, onEdit, onDelete }: { label: string; onEdit: () => void; onDelete: () => void }) {
  return (
    <span className="row-actions">
      <button className="icon-action" type="button" aria-label={`Modifier ${label}`} onClick={onEdit}>
        <Icon name="edit" />
      </button>
      <button
        className="icon-action destructive-button"
        type="button"
        aria-label={`Supprimer ${label}`}
        onClick={onDelete}
      >
        <Icon name="trash" />
      </button>
    </span>
  )
}

function StepCard({
  step,
  busy,
  onToggle,
  onEdit,
  onDelete,
}: {
  step: SavingsPlanStep
  busy: boolean
  onToggle: () => void
  onEdit: () => void
  onDelete: () => void
}) {
  const done = step.status === 'done'
  const status = stepStatuses[step.status]
  return (
    <article className="work-contract-card savings-plan-card">
      <button
        className={`savings-plan-toggle${done ? ' done' : ''}`}
        type="button"
        aria-pressed={done}
        aria-label={`Étape terminée : ${step.title}`}
        title={done ? "Rouvrir l'étape" : "Terminer l'étape"}
        disabled={busy}
        onClick={onToggle}
      >
        {done && <Icon name="check" />}
      </button>
      <span className="work-list-copy">
        <span className="work-list-heading">
          <strong>{step.title}</strong>
          <StatusBadge tone={status.tone}>{status.label}</StatusBadge>
          {isLate(step) && <StatusBadge tone="warning">En retard</StatusBadge>}
        </span>
        {(step.completed_on || step.due_date) && (
          <small>
            {step.completed_on
              ? `Terminée le ${formatDate(step.completed_on)}`
              : `Échéance : ${formatDate(step.due_date)}`}
          </small>
        )}
        {step.notes && <small>{step.notes}</small>}
        {step.target_amount !== null && (
          <ProgressBar value={(Number(step.done_amount) / Number(step.target_amount)) * 100} />
        )}
      </span>
      {(step.target_amount !== null || Number(step.done_amount) > 0) && (
        <span className="work-list-value">
          <strong>{money(step.done_amount)}</strong>
          {step.target_amount !== null && <small>sur {money(step.target_amount)}</small>}
        </span>
      )}
      <RowActions label={step.title} onEdit={onEdit} onDelete={onDelete} />
    </article>
  )
}

function PerformanceCard({
  item,
  onOpen,
  onEdit,
  onDelete,
}: {
  item: SavingsPlanAccount
  onOpen: () => void
  onEdit: () => void
  onDelete: () => void
}) {
  const stalePrices = item.prices_updated_on !== null && daysSince(item.prices_updated_on) > STALE_PRICE_DAYS
  return (
    <article className="work-contract-card savings-plan-card">
      <span className="work-list-icon"><Icon name="trend" /></span>
      <span className="work-list-copy">
        <span className="work-list-heading">
          <button className="savings-plan-account-link" type="button" onClick={onOpen}>{item.account_name}</button>
          {stalePrices && <StatusBadge tone="warning">Cours à actualiser</StatusBadge>}
        </span>
        <small>
          {money(item.current_value)} aujourd'hui · {money(item.start_value)} le {formatDate(item.started_on)}
          {' · '}achats nets {signedMoney(item.net_invested)}
        </small>
        <small>
          Livret à {maskNumericValue(`${Number(item.reference_rate).toLocaleString('fr-FR')} %`)} :{' '}
          {signedMoney(item.reference_gain)}
          {item.prices_updated_on && ` · cours du ${formatDate(item.prices_updated_on)}`}
        </small>
      </span>
      <span className="work-list-value">
        <strong className={toneOf(item.gain)}>{signedMoney(item.gain)}</strong>
        <small>{signedPercent(item.return_rate)}</small>
      </span>
      <RowActions label={`le suivi de ${item.account_name}`} onEdit={onEdit} onDelete={onDelete} />
    </article>
  )
}

const text = (form: FormData, name: string) => String(form.get(name) ?? '').trim()
const optional = (form: FormData, name: string) => text(form, name) || null

function FormModal({
  title,
  description,
  submitLabel,
  children,
  onClose,
  onSuccess,
  save,
}: {
  title: string
  description?: string
  submitLabel: string
  children: ReactNode
  onClose: () => void
  onSuccess: () => Promise<void>
  save: (form: FormData) => Promise<unknown>
}) {
  const formId = useId()
  const mutation = useMutation({ mutationFn: save, onSuccess })
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    mutation.mutate(new FormData(event.currentTarget))
  }
  return (
    <Modal
      title={title}
      description={description}
      onClose={onClose}
      actions={(
        <>
          <button className="text-button" type="button" onClick={onClose}>Annuler</button>
          <button className="primary-button" type="submit" form={formId} disabled={mutation.isPending}>
            {mutation.isPending ? 'Enregistrement…' : submitLabel}
          </button>
        </>
      )}
    >
      <form className="modal-form work-modal-form" id={formId} onSubmit={submit}>
        {mutation.error && (
          <p className="form-error work-modal-wide" role="alert">{errorMessage(mutation.error)}</p>
        )}
        {children}
      </form>
    </Modal>
  )
}

function StepFormModal({
  step,
  onClose,
  onSuccess,
}: {
  step?: SavingsPlanStep
  onClose: () => void
  onSuccess: () => Promise<void>
}) {
  return (
    <FormModal
      title={step ? "Modifier l'étape" : 'Ajouter une étape'}
      submitLabel={step ? 'Enregistrer' : 'Ajouter'}
      onClose={onClose}
      onSuccess={onSuccess}
      save={(form) => {
        const payload = {
          title: text(form, 'title'),
          status: text(form, 'status'),
          target_amount: optional(form, 'target_amount'),
          done_amount: text(form, 'done_amount') || '0',
          due_date: optional(form, 'due_date'),
          notes: optional(form, 'notes'),
        }
        return step
          ? apiPatch(`/savings-plan/steps/${step.id}`, payload)
          : apiPost('/savings-plan/steps', payload)
      }}
    >
      <Field label="Étape">
        <FormInput name="title" defaultValue={step?.title} maxLength={160} required autoFocus />
      </Field>
      <div className="work-form-grid">
        <Field label="Montant visé (facultatif)">
          <FormInput type="number" name="target_amount" min="0.01" step="0.01" defaultValue={step?.target_amount ?? ''} />
        </Field>
        <Field label="Déjà fait" hint="Total cumulé, à mettre à jour après chaque versement">
          <FormInput type="number" name="done_amount" min="0" step="0.01" defaultValue={step?.done_amount ?? '0'} />
        </Field>
      </div>
      <div className="work-form-grid">
        <Field label="Statut">
          <FormSelect name="status" defaultValue={step?.status ?? 'todo'}>
            {Object.entries(stepStatuses).map(([value, { label }]) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </FormSelect>
        </Field>
        <Field label="Échéance (facultative)">
          <FormInput type="date" name="due_date" defaultValue={step?.due_date ?? ''} />
        </Field>
      </div>
      <Field label="Notes (facultatif)">
        <FormTextarea name="notes" defaultValue={step?.notes ?? ''} maxLength={500} rows={3} />
      </Field>
    </FormModal>
  )
}

function DecisionFormModal({
  decision,
  onClose,
  onSuccess,
}: {
  decision?: SavingsPlanDecision
  onClose: () => void
  onSuccess: () => Promise<void>
}) {
  return (
    <FormModal
      title={decision ? 'Modifier la décision' : 'Noter une décision'}
      submitLabel={decision ? 'Enregistrer' : 'Ajouter'}
      onClose={onClose}
      onSuccess={onSuccess}
      save={(form) => {
        const payload = {
          decided_on: text(form, 'decided_on'),
          title: text(form, 'title'),
          reason: optional(form, 'reason'),
          review_condition: optional(form, 'review_condition'),
        }
        return decision
          ? apiPatch(`/savings-plan/decisions/${decision.id}`, payload)
          : apiPost('/savings-plan/decisions', payload)
      }}
    >
      <Field label="Décision">
        <FormInput name="title" defaultValue={decision?.title} maxLength={160} required autoFocus />
      </Field>
      <Field label="Date">
        <FormInput type="date" name="decided_on" defaultValue={decision?.decided_on ?? localDateInputValue()} required />
      </Field>
      <Field label="Pourquoi (facultatif)">
        <FormTextarea name="reason" defaultValue={decision?.reason ?? ''} maxLength={1000} rows={3} />
      </Field>
      <Field label="Ce qui me ferait changer d'avis (facultatif)">
        <FormTextarea name="review_condition" defaultValue={decision?.review_condition ?? ''} maxLength={500} rows={2} />
      </Field>
    </FormModal>
  )
}

function AccountFormModal({
  item,
  accounts,
  defaultRate,
  onClose,
  onSuccess,
}: {
  item?: SavingsPlanAccount
  accounts: Account[]
  defaultRate: string
  onClose: () => void
  onSuccess: () => Promise<void>
}) {
  const today = localDateInputValue()
  const [startedOn, setStartedOn] = useState(item?.started_on ?? today)
  const [accountId, setAccountId] = useState(item?.account_id ?? accounts[0]?.id)
  const holdings = useQuery({
    queryKey: ['savings-plan', 'holdings', accountId],
    queryFn: () => apiGet<Holding[]>(`/holdings?account_id=${accountId}`),
    enabled: !item && accountId !== undefined,
  })
  const currentValue = (holdings.data ?? []).reduce((total, holding) => total + Number(holding.market_value), 0)
  // The server captures today's value itself; any other date needs an explicit one.
  const valueRequired = Boolean(item) || startedOn !== today
  return (
    <FormModal
      title={item ? `Suivi de ${item.account_name}` : 'Suivre un compte'}
      description={item
        ? 'Le gain est mesuré à partir de la date et de la valeur de départ.'
        : "Mettez d'abord à jour les cours et les opérations de ce compte dans Patrimoine : un oubli fausserait le gain."}
      submitLabel={item ? 'Enregistrer' : 'Suivre'}
      onClose={onClose}
      onSuccess={onSuccess}
      save={(form) => {
        const startValue = optional(form, 'start_value')
        const payload = {
          started_on: text(form, 'started_on'),
          reference_rate: text(form, 'reference_rate'),
          ...(startValue !== null ? { start_value: startValue } : {}),
        }
        return item
          ? apiPatch(`/savings-plan/accounts/${item.id}`, payload)
          : apiPost('/savings-plan/accounts', { ...payload, account_id: accountId })
      }}
    >
      {!item && (
        <Field label="Compte">
          <FormSelect value={accountId} onChange={(event) => setAccountId(Number(event.target.value))} required>
            {accounts.map((account) => (
              <option key={account.id} value={account.id}>{account.name}</option>
            ))}
          </FormSelect>
        </Field>
      )}
      <Field
        label="Date de départ"
        hint="Les achats et ventes de ce jour comptent déjà comme des versements ou des retraits"
      >
        <FormInput
          type="date"
          name="started_on"
          max={today}
          value={startedOn}
          onChange={(event) => setStartedOn(event.target.value)}
          required
        />
      </Field>
      <Field
        label="Valeur des titres ce jour-là"
        hint={holdings.data?.length === 0
          ? "Ce compte n'a pas encore d'actif : ajoutez-les d'abord dans Patrimoine"
          : valueRequired
            ? 'Valeur de tout le compte avant les opérations de ce jour, hors espèces'
            : `Laissez vide pour utiliser la valeur actuelle${holdings.data ? ` (${money(currentValue)})` : ''}, opérations du jour déduites`}
      >
        <FormInput
          type="number"
          name="start_value"
          min="0"
          step="0.01"
          defaultValue={item?.account_start_value ?? ''}
          required={valueRequired}
        />
      </Field>
      <Field label="Taux du livret de comparaison (% par an)">
        <FormInput
          type="number"
          name="reference_rate"
          min="0"
          max="20"
          step="0.001"
          defaultValue={Number(item?.reference_rate ?? defaultRate)}
          required
        />
      </Field>
    </FormModal>
  )
}
