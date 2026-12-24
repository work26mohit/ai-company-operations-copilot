import { useCallback, useEffect, useState } from 'react'
import { ArrowRight, Briefcase, FileSpreadsheet, Receipt, ShieldCheck, Ticket } from 'lucide-react'
import { Link } from 'react-router-dom'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { Card } from '../../components/ui/Card'
import { operationsService } from '../../services/operations/operationsService'
import type {
  CustomerSummary,
  InvoiceSummary,
  OrderSummary,
  SupportTicketSummary,
} from '../../types/operations'
import { extractApiErrorMessage } from '../../utils/errors'

type TabKey = 'customers' | 'orders' | 'invoices' | 'tickets'

const PAGE_SIZE = 10

export function OperationsDataPage() {
  const [activeTab, setActiveTab] = useState<TabKey>('orders')
  const [offset, setOffset] = useState(0)
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [total, setTotal] = useState(0)
  const [customers, setCustomers] = useState<CustomerSummary[]>([])
  const [orders, setOrders] = useState<OrderSummary[]>([])
  const [invoices, setInvoices] = useState<InvoiceSummary[]>([])
  const [tickets, setTickets] = useState<SupportTicketSummary[]>([])

  const loadTab = useCallback(async (tab: TabKey, pageOffset: number) => {
    setIsLoading(true)
    setError(null)
    try {
      if (tab === 'customers') {
        const res = await operationsService.listCustomers(PAGE_SIZE, pageOffset)
        setCustomers(res.items)
        setTotal(res.total)
      } else if (tab === 'orders') {
        const res = await operationsService.listOrders(PAGE_SIZE, pageOffset)
        setOrders(res.items)
        setTotal(res.total)
      } else if (tab === 'invoices') {
        const res = await operationsService.listInvoices(PAGE_SIZE, pageOffset)
        setInvoices(res.items)
        setTotal(res.total)
      } else {
        const res = await operationsService.listTickets(PAGE_SIZE, pageOffset)
        setTickets(res.items)
        setTotal(res.total)
      }
    } catch (err) {
      setError(extractApiErrorMessage(err, 'Unable to load authorized business records'))
    } finally {
      setIsLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadTab(activeTab, offset)
  }, [activeTab, offset, loadTab])

  const switchTab = (next: TabKey) => {
    setActiveTab(next)
    setOffset(0)
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="text-2xl font-bold text-slate-900">Business Operations Explorer</h1>
          <p className="mt-1 text-sm text-slate-600">
            Lightweight read-only view of synthetic customers, orders, invoices, and support tickets within your authorization scope.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="emerald">Read-Only (Phase 5)</Badge>
          <Link
            to="/assistant"
            className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-indigo-700"
          >
            Query in AI Assistant
            <ArrowRight className="h-3.5 w-3.5" />
          </Link>
        </div>
      </div>

      <div className="flex items-start gap-2.5 rounded-xl border border-indigo-200 bg-indigo-50 px-4 py-3 text-xs text-indigo-900">
        <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-indigo-600" />
        <span>
          <strong>Read-Only Boundary:</strong> Phase 5 supports authorized reads and deterministic refund eligibility evaluation only. Refunds, ticket creation, and order updates require Phase 6 human-in-the-loop approvals.
        </span>
      </div>

      <div className="flex flex-wrap gap-2">
        {(
          [
            { key: 'orders', label: 'Orders', icon: Briefcase },
            { key: 'customers', label: 'Customers', icon: FileSpreadsheet },
            { key: 'invoices', label: 'Invoices', icon: Receipt },
            { key: 'tickets', label: 'Support Tickets', icon: Ticket },
          ] as const
        ).map((tab) => {
          const Icon = tab.icon
          const selected = activeTab === tab.key
          return (
            <button
              key={tab.key}
              type="button"
              onClick={() => switchTab(tab.key)}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
                selected
                  ? 'border-indigo-600 bg-indigo-600 text-white'
                  : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              {tab.label}
            </button>
          )
        })}
      </div>

      <Card
        title={
          activeTab === 'customers'
            ? `Customers (${total})`
            : activeTab === 'orders'
              ? `Orders (${total})`
              : activeTab === 'invoices'
                ? `Invoices (${total})`
                : `Support Tickets (${total})`
        }
        description="Scoped strictly by verified server identity and role."
      >
        {isLoading ? (
          <p className="text-sm text-slate-500">Loading authorized business records...</p>
        ) : error ? (
          <p role="alert" className="text-sm text-rose-600">
            {error}
          </p>
        ) : total === 0 ? (
          <p className="text-sm text-slate-500">
            No authorized {activeTab} found for your account scope. Ask an administrator to run the synthetic seed CLI if needed.
          </p>
        ) : (
          <div className="space-y-4">
            {activeTab === 'orders' && (
              <div className="overflow-x-auto">
                <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                  <thead className="bg-slate-50 text-slate-600">
                    <tr>
                      <th className="px-3 py-2 font-semibold">Order</th>
                      <th className="px-3 py-2 font-semibold">Customer</th>
                      <th className="px-3 py-2 font-semibold">Status</th>
                      <th className="px-3 py-2 font-semibold">Total</th>
                      <th className="px-3 py-2 font-semibold">Items</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {orders.map((ord) => (
                      <tr key={ord.order_reference}>
                        <td className="px-3 py-2 font-mono font-semibold text-slate-900">
                          {ord.order_reference}
                        </td>
                        <td className="px-3 py-2 font-mono text-slate-700">
                          {ord.customer_reference}
                        </td>
                        <td className="px-3 py-2">
                          <Badge
                            variant={
                              ord.status === 'delivered'
                                ? 'emerald'
                                : ord.status === 'cancelled' || ord.status === 'refunded'
                                  ? 'rose'
                                  : 'amber'
                            }
                          >
                            {ord.status}
                          </Badge>
                        </td>
                        <td className="px-3 py-2 font-medium text-slate-900">
                          {ord.total_amount} {ord.currency}
                        </td>
                        <td className="px-3 py-2 text-slate-600">{ord.item_count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {activeTab === 'customers' && (
              <div className="overflow-x-auto">
                <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                  <thead className="bg-slate-50 text-slate-600">
                    <tr>
                      <th className="px-3 py-2 font-semibold">Reference</th>
                      <th className="px-3 py-2 font-semibold">Name</th>
                      <th className="px-3 py-2 font-semibold">Company</th>
                      <th className="px-3 py-2 font-semibold">Masked Email</th>
                      <th className="px-3 py-2 font-semibold">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {customers.map((cust) => (
                      <tr key={cust.customer_reference}>
                        <td className="px-3 py-2 font-mono font-semibold text-slate-900">
                          {cust.customer_reference}
                        </td>
                        <td className="px-3 py-2 font-medium text-slate-900">{cust.name}</td>
                        <td className="px-3 py-2 text-slate-600">{cust.company_name ?? '—'}</td>
                        <td className="px-3 py-2 font-mono text-slate-500">{cust.masked_email}</td>
                        <td className="px-3 py-2">
                          <Badge variant={cust.status === 'active' ? 'emerald' : 'slate'}>
                            {cust.status}
                          </Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {activeTab === 'invoices' && (
              <div className="overflow-x-auto">
                <table className="min-w-full divide-y divide-slate-200 text-left text-xs">
                  <thead className="bg-slate-50 text-slate-600">
                    <tr>
                      <th className="px-3 py-2 font-semibold">Invoice</th>
                      <th className="px-3 py-2 font-semibold">Order</th>
                      <th className="px-3 py-2 font-semibold">Amount</th>
                      <th className="px-3 py-2 font-semibold">Status</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {invoices.map((inv) => (
                      <tr key={inv.invoice_reference ?? inv.order_reference ?? 'inv'}>
                        <td className="px-3 py-2 font-mono font-semibold text-slate-900">
                          {inv.invoice_reference}
                        </td>
                        <td className="px-3 py-2 font-mono text-slate-700">
                          {inv.order_reference}
                        </td>
                        <td className="px-3 py-2 font-medium text-slate-900">
                          {inv.amount} {inv.currency}
                        </td>
                        <td className="px-3 py-2">
                          <Badge variant={inv.status === 'paid' ? 'emerald' : 'amber'}>
                            {inv.status}
                          </Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {activeTab === 'tickets' && (
              <ul className="space-y-2.5 text-xs">
                {tickets.map((tkt) => (
                  <li
                    key={tkt.ticket_reference}
                    className="rounded-lg border border-slate-200 bg-slate-50 p-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge variant="indigo">{tkt.ticket_reference}</Badge>
                        {tkt.customer_reference && (
                          <Badge variant="slate">{tkt.customer_reference}</Badge>
                        )}
                        {tkt.order_reference && <Badge variant="slate">{tkt.order_reference}</Badge>}
                      </div>
                      <div className="flex items-center gap-1.5">
                        <Badge variant={tkt.priority === 'high' ? 'rose' : 'amber'}>
                          {tkt.priority}
                        </Badge>
                        <Badge variant={tkt.status === 'open' ? 'indigo' : 'emerald'}>
                          {tkt.status}
                        </Badge>
                      </div>
                    </div>
                    <p className="mt-1.5 font-semibold text-slate-900">{tkt.subject}</p>
                    {tkt.untrusted_description_summary && (
                      <p className="mt-1 text-slate-600">{tkt.untrusted_description_summary}</p>
                    )}
                  </li>
                ))}
              </ul>
            )}

            {total > PAGE_SIZE && (
              <div className="flex items-center justify-between border-t border-slate-100 pt-3 text-xs text-slate-600">
                <span>
                  Showing {offset + 1}–{Math.min(offset + PAGE_SIZE, total)} of {total}
                </span>
                <div className="flex gap-2">
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={offset === 0}
                    onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                  >
                    Previous
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    disabled={offset + PAGE_SIZE >= total}
                    onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                  >
                    Next
                  </Button>
                </div>
              </div>
            )}
          </div>
        )}
      </Card>
    </div>
  )
}
