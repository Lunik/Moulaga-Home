export type Money = string

export type ProfileRole = 'admin' | 'member'

export interface ProfileReference {
  id: number
  name: string
  avatar: string | null
  color: string
}

export interface UserProfile extends ProfileReference {
  role: ProfileRole
  active: boolean
  has_pin: boolean
}

export interface ProfileSession {
  profile: UserProfile
}

export interface ProfileOwnership {
  account_ids: number[]
  real_estate_asset_ids: number[]
  debt_ids: number[]
  work_contract_ids: number[]
  pay_slip_ids: number[]
  pension_profile_ids: number[]
}

export interface ProfileInput {
  name: string
  avatar?: string | null
  color: string
  pin?: string | null
  active?: boolean
}

export interface Overview {
  balance: Money
  income_current_month: Money
  expenses_current_month: Money
  net_current_month: Money
  budget_current_month: Money
  budget_remaining: Money
}

export interface Account {
  id: number
  name: string
  type: string
  currency: string
  initial_balance: Money
  balance: Money
  institution: string | null
  regional_entity: string | null
  account_number: string | null
  archived: boolean
  savings_product: string | null
  annual_interest_rate: string | null
  legal_cap: Money | null
  missing_snapshot_periods: string[]
  owner_profile_ids?: number[]
  profile_share?: Money
  total_balance?: Money
}

export interface AccountSnapshot {
  id: number
  account_id: number
  period: string
  balance: Money
  attachment_count: number
}

export interface AccountSnapshotImportResult {
  imported_count: number
  created_count: number
  updated_count: number
  snapshots: AccountSnapshot[]
}

export interface AccountHistoryPoint {
  period: string
  balance: Money
}

export interface AccountInstitutionHistoryPoint {
  period: string
  institution: string
  balance: Money
}

export interface AccountDetail extends Account {
  history: AccountHistoryPoint[]
}

export interface Category {
  id: number
  name: string
  kind: 'income' | 'expense'
  color: string
  monthly_budget: Money | null
  planned_this_month: Money
  parent_id: number | null
  archived: boolean
  is_default: boolean
}

export interface CategoryRemovalResult {
  action: 'archived' | 'deleted'
}

export interface StoredAttachment {
  id: number
  original_name: string
  storage_path: string
  content_type: string | null
  size: number
}

export type DocumentKind =
  | 'snapshot'
  | 'recurring'
  | 'debt'
  | 'real_estate'
  | 'work_contract'
  | 'payslip'
  | 'rental_payment'
  | 'rental_statement'
  | 'rental_expense'

export interface DocumentItem {
  id: number
  kind: DocumentKind
  resource_id: number
  account_id: number | null
  resource_label: string
  resource_context: string
  reference: string | null
  original_name: string
  content_type: string | null
  size: number
  created_at: string
  download_url: string
}

export interface DocumentResource {
  kind: DocumentKind
  resource_id: number
  account_id: number | null
  label: string
  context: string
  reference: string | null
  can_upload: boolean
}

export interface DocumentKindSummary {
  kind: DocumentKind
  label: string
  total_resources: number
  covered_resources: number
  missing_resources: number
  document_count: number
}

export interface DocumentCenter {
  stats: {
    total_documents: number
    total_size: number
    total_resources: number
    covered_resources: number
    missing_resources: number
  }
  kinds: DocumentKindSummary[]
  documents: DocumentItem[]
  resources_without_documents: DocumentResource[]
  ignored_resources: DocumentResource[]
}

export type UpdatePromptPriority = 'important' | 'review' | 'suggestion'

export type UpdatePromptTarget =
  | 'account'
  | 'accounts'
  | 'recurring'
  | 'holdings'
  | 'holding_operations'
  | 'real_estate'
  | 'debts'
  | 'documents'
  | 'work_contract'
  | 'payslips'
  | 'pension'

export interface UpdatePrompt {
  id: string
  kind: string
  priority: UpdatePromptPriority
  title: string
  detail: string
  action_label: string
  target: UpdatePromptTarget
  resource_id: number | null
  period: string | null
  document_kind: DocumentKind | null
  ignore_mode: 'snooze' | 'document'
  recurrence_days: number | null
}

export interface UpdatePromptCenter {
  generated_at: string
  prompts: UpdatePrompt[]
}

export interface UpdatePromptIgnoreResult {
  mode: 'snooze' | 'document'
  snoozed_until: string | null
}

export interface AccountSnapshotAttachment extends StoredAttachment {
  snapshot_id: number
}

export interface MonthlyPoint {
  month: string
  income: Money
  expenses: Money
  net: Money
}

export interface CategoryBreakdown {
  category_id: number | null
  category_name: string
  amount: Money
  budget: Money | null
}

export interface AppSettings {
  theme: 'light' | 'dark' | 'system'
  date_format: 'localized' | 'day-month-year' | 'YYYY-MM-DD'
  navigation_style: 'sidebar' | 'topbar' | 'compact'
  budget_cycle_start_day: number
}

export interface BudgetCycle {
  start: string
  end: string
  start_day: number
}

export interface BudgetOverview {
  cycle: BudgetCycle
  income: Money
  expenses: Money
  net: Money
  budget_remaining: Money
  upcoming_recurring_amount: Money
  upcoming_recurring_count: number
  savings_contributions: Money
}

export interface CashflowFlow {
  key: string
  label: string
  inflow: Money
  outflow: Money
  net: Money
}

export interface SpendingNode {
  category_id: number | null
  category_name: string
  amount: Money
  occurrence_count: number
  children: SpendingNode[]
}

export type RecurringType =
  | 'uncategorized'
  | 'subscription'
  | 'rent'
  | 'energy'
  | 'telecom'
  | 'auto_insurance'
  | 'home_insurance'
  | 'health_insurance'
  | 'credit_insurance'
  | 'loan_payment'
  | 'tax'
  | 'salary'
  | 'rental_income'
  | 'rental_charge'
  | 'transfer'
  | 'other'

export interface RecurringSeries {
  id: number
  label: string
  account_id: number
  account_name?: string
  category_id: number | null
  category_name?: string | null
  amount: Money | null
  total_amount: Money | null
  profile_share: Money | null
  frequency: 'weekly' | 'monthly' | 'quarterly' | 'yearly'
  next_due: string
  amount_type: 'fixed' | 'variable'
  status: 'active' | 'paused' | 'ended'
  recurring_type: RecurringType
  custom_type: string | null
  credit_insurance_rate: string | null
  attachment_count: number
}

export interface RecurringForecastItem {
  series_id: number
  label: string
  due_date: string
  amount: Money
  account_name: string
  category_name: string | null
  status?: 'active' | 'paused' | 'ended'
  color?: string
}

export interface Debt {
  id: number
  name: string
  debt_type: 'consumer_credit' | 'mortgage' | 'other'
  principal: Money
  balance: Money
  interest_rate: string | null
  minimum_payment: Money | null
  account_id: number | null
  recurring_series_repayment_id: number | null
  recurring_series_insurance_id: number | null
  recurring_series_name_repayment: string | null
  recurring_series_name_insurance: string | null
  paid: Money
  progress: number
  due_date?: string | null
  color?: string
  archived?: boolean
  attachment_count: number
  owners?: ProfileReference[]
  active_profile_balance?: Money
  total_balance?: Money
  active_profile_minimum_payment?: Money
  total_minimum_payment?: Money
}

export interface RealEstateAsset {
  id: number
  name: string
  property_type: string
  address: string | null
  acquired_on: string | null
  purchase_price: Money
  current_value: Money | null
  ownership_share: string
  debt_ids: number[]
  debts: RealEstateDebt[]
  debt_balance: Money
  owned_purchase_price: Money
  owned_value: Money
  gain: Money
  net_equity: Money
  attachment_count: number
  icon_path?: string | null
  owners?: ProfileReference[]
  active_profile_purchase_price?: Money
  active_profile_owned_value?: Money
  active_profile_debt_balance?: Money
  active_profile_gain?: Money
  total_owned_value?: Money
  active_profile_net_equity?: Money
  total_net_equity?: Money
}

export interface RealEstateDebt {
  id: number
  name: string
  balance: Money
  recurring_series_repayment_id: number | null
  recurring_series_insurance_id: number | null
  recurring_series_name_repayment: string | null
  recurring_series_name_insurance: string | null
}

export interface Holding {
  id: number
  account_id: number
  name: string
  symbol: string | null
  asset_class: string
  quantity: string
  average_price: Money
  current_price: Money
  unrealized_cost_basis: Money
  realized_cost_basis: Money
  total_cost_basis: Money
  market_value: Money
  unrealized_gain: Money
  realized_gain: Money
  total_gain: Money
  cost_basis: Money
  gain: Money
  operation_count: number
  active_profile_quantity?: string
  active_profile_cost_basis?: Money
  active_profile_unrealized_cost_basis?: Money
  active_profile_realized_cost_basis?: Money
  active_profile_total_cost_basis?: Money
  active_profile_market_value?: Money
  active_profile_unrealized_gain?: Money
  active_profile_realized_gain?: Money
  active_profile_total_gain?: Money
}

export interface HoldingOperation {
  id: number
  holding_id: number
  operation_type: 'buy' | 'sell'
  quantity: string
  unit_price: Money
  total_value: Money
  realized_cost_basis: Money | null
  realized_gain: Money | null
  quantity_delta: string
  cash_flow: Money
  occurred_on: string
  created_at: string
}

export interface HoldingOperationResult {
  holding: Holding
  operation: HoldingOperation
}

export interface PortfolioAllocation {
  asset_class: string
  market_value: Money
  weight: number
}

export interface PortfolioSummary {
  cost_basis: Money
  unrealized_cost_basis: Money
  realized_cost_basis: Money
  total_cost_basis: Money
  market_value: Money
  unrealized_gain: Money
  realized_gain: Money
  total_gain: Money
  gain: Money
  contributions_total: Money
  holdings: number
  properties: number
}

export interface PerformancePoint {
  period: string
  contributions: Money
  cumulative_contributions: Money
  market_value?: Money
  cost_basis?: Money
  unrealized_cost_basis?: Money
  realized_cost_basis?: Money
  total_cost_basis?: Money
  unrealized_gain?: Money
  realized_gain?: Money
  total_gain?: Money
  gain?: Money
}

export interface AssetPerformancePoint {
  period: string
  market_value: Money
  cost_basis: Money
  unrealized_cost_basis: Money
  realized_cost_basis: Money
  total_cost_basis: Money
  unrealized_gain: Money
  realized_gain: Money
  total_gain: Money
  gain: Money
}

export interface NetWorthSummary {
  cash: Money
  investments: Money
  real_estate: Money
  debts: Money
  net_worth: Money
}

export interface NetWorthPoint {
  period: string
  net_worth: Money
}

export interface Household {
  id: number
  name: string
  members: HouseholdMember[]
}

export interface HouseholdMember {
  id: number
  household_id: number
  name: string
  role: 'owner' | 'admin' | 'member' | 'viewer'
}

export interface SharedAccount {
  id: number
  household_id: number
  account_id: number
  permission: 'view' | 'edit'
  account_name?: string
  balance?: Money
}

export interface SharedGoal {
  id: number
  household_id: number | null
  name: string
  target_amount: Money
  current_amount: Money
  due_date: string | null
  account_id: number | null
  progress: number
}

export interface GoalContribution {
  id: number
  goal_id: number
  amount: Money
  occurred_on: string
  member_id: number | null
  member_name?: string
  note: string | null
}

export interface WorkContract {
  id: number
  employer: string
  position: string
  contract_type: string
  start_date: string
  end_date: string | null
  gross_annual_salary: Money
  payment_period_months: number
  work_percentage: number
  recurring_series_id: number | null
  status: 'active' | 'ended'
  notes: string | null
  attachment_count: number
}

export interface PaySlipAttachment {
  id: number
  payslip_id: number
  original_name: string
  stored_path: string
  content_type: string | null
  size: number
}

export interface PaySlip {
  id: number
  contract_id: number | null
  period: string
  gross_salary: Money
  taxable_net: Money
  net_before_tax: Money
  pas_rate: string
  pas_amount: Money
  net_after_tax: Money
  bonuses: Money
  employer_contributions: Money
  employer_profit_sharing: Money
  hours_worked: string | null
  overtime_hours: string | null
  notes: string | null
  attachments: PaySlipAttachment[]
}

export interface PensionProfile {
  id: number
  birth_year: number
  birth_month: number
  target_retirement_age: number
  validated_quarters: number
  required_quarters: number
  estimated_monthly_pension: Money
  target_monthly_income: Money
  income_growth_scenario: 'none' | 'regular' | 'strong_early' | 'strong_late'
  future_work_percentage: number
  planned_unemployment_months: number
  notes: string | null
  payslip_quarters: number
  estimated_total_quarters: number
  quarter_calculation: PensionQuarterYear[]
  unsupported_payslip_years: number[]
  projection: PensionProjection | null
}

export interface PensionProjection {
  reference_annual_gross: Money
  payslip_count: number
  covered_years: number[]
  annual_social_security_ceiling: Money
  simulated_end_annual_gross: Money
  income_evolution: PensionIncomePoint[]
  scenarios: PensionProjectionScenario[]
  long_career: LongCareerAssessment
}

export interface PensionIncomePoint {
  age_years: number
  annual_gross: Money
}

export interface PensionProjectionScenario {
  kind: 'long_career' | 'target' | 'legal_age' | 'full_rate_automatic'
  age_years: number
  age_months: number
  projected_quarters: number
  base_monthly_pension: Money
  complementary_monthly_pension: Money
  total_monthly_pension: Money
}

export interface LongCareerAssessment {
  status: 'eligible' | 'insufficient_early_records' | 'insufficient_projected_quarters'
  cutoff_year: number
  required_early_quarters: number
  entered_early_quarters: number
  projected_quarters_at_63: number
  required_total_quarters: number
}

export interface PensionQuarterYear {
  year: number
  gross_salary: Money
  quarter_threshold: Money
  validated_quarters: number
  next_quarter_remaining: Money | null
}

export interface WorkSummary {
  active_contracts_count: number
  latest_net_after_tax: Money
  ytd_taxable_net: Money
  ytd_net_after_tax: Money
  ytd_gross: Money
  ytd_bonuses: Money
  ytd_profit_sharing: Money
  average_pas_rate: string
  estimated_pension: Money
  declared_validated_quarters: number
  payslip_quarters: number
  validated_quarters: number
  required_quarters: number
}

export type RentalFrequency = 'monthly' | 'quarterly' | 'yearly'
export type RentalChargeKind =
  | 'condo_fees'
  | 'insurance'
  | 'property_tax'
  | 'management'
  | 'utilities'
  | 'other'
export type RentalExpenseKind = 'works' | 'repair' | 'furniture' | 'fees' | 'tax' | 'other'

export interface RentalLease {
  id: number
  asset_id: number
  asset_name: string
  tenant_name: string
  start_date: string
  end_date: string | null
  rent_amount: Money
  charges_amount: Money
  deposit_amount: Money
  payment_day: number
  furnished: boolean
  recurring_series_id: number | null
  notes: string | null
  active: boolean
  monthly_total: Money
}

export interface RentalRentPeriod {
  lease_id: number
  period: string
  due_date: string
  amount_due: Money
  amount_received: Money
  management_fees: Money
  net_amount: Money
  received_on: string | null
  payment_id: number | null
  notes: string | null
  attachment_count: number
}

export interface RentalPayment {
  id: number
  lease_id: number
  period: string
  amount_received: Money
  received_on: string | null
  notes: string | null
}

export interface RentalCharge {
  id: number
  asset_id: number
  asset_name: string
  kind: RentalChargeKind
  label: string
  provider: string | null
  amount: Money
  fee_rate: string | null
  fee_vat_rate: string | null
  frequency: RentalFrequency
  start_date: string
  end_date: string | null
  statement_expected: boolean
  recurring_series_id: number | null
  notes: string | null
  active: boolean
  annual_amount: Money
  missing_statement_periods: string[]
}

export interface RentalChargeStatement {
  id: number
  asset_id: number
  charge_id: number | null
  period: string
  amount: Money
  recoverable_amount: Money
  notes: string | null
  attachment_count: number
}

export interface RentalExpense {
  id: number
  asset_id: number
  spent_on: string
  kind: RentalExpenseKind
  label: string
  amount: Money
  notes: string | null
  attachment_count: number
}

export interface RentalPropertySummary {
  asset_id: number
  asset_name: string
  property_type: string
  purchase_price: Money
  active_lease_count: number
  monthly_rent: Money
  rent_due_to_date: Money
  rent_received: Money
  charges: Money
  exceptional_expenses: Money
  net_income: Money
  gross_yield: string | null
  net_yield: string | null
  occupancy_rate: string
  missing_statement_count: number
}

export interface RentalMonthPoint {
  period: string
  rent_due: Money
  rent_received: Money
  charges: Money
  exceptional_expenses: Money
  net: Money
}

export interface RentalSummary {
  year: number
  properties: RentalPropertySummary[]
  rent_due_to_date: Money
  rent_received: Money
  charges: Money
  exceptional_expenses: Money
  net_income: Money
  months: RentalMonthPoint[]
}

export type SavingsPlanStepStatus = 'todo' | 'in_progress' | 'done'

export interface SavingsPlanStep {
  id: number
  title: string
  status: SavingsPlanStepStatus
  target_amount: Money | null
  done_amount: Money
  due_date: string | null
  completed_on: string | null
  notes: string | null
}

export interface SavingsPlanDecision {
  id: number
  decided_on: string
  title: string
  reason: string | null
  review_condition: string | null
}

export interface SavingsPlanAccount {
  id: number
  account_id: number
  account_name: string
  started_on: string
  account_start_value: Money
  reference_rate: string
  start_value: Money
  net_invested: Money
  current_value: Money
  gain: Money
  return_rate: string | null
  reference_gain: Money
  prices_updated_on: string | null
}

export interface SavingsPlanPerformance {
  accounts: SavingsPlanAccount[]
  start_value: Money
  net_invested: Money
  current_value: Money
  gain: Money
  return_rate: string | null
  reference_gain: Money
}
