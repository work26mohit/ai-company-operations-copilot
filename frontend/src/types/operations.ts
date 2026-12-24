export interface CustomerSummary {
  customer_reference: string
  name: string
  company_name: string | null
  masked_email: string
  status: string
  created_at: string
}

export interface OrderSummary {
  order_reference: string
  customer_reference: string
  status: string
  order_date: string
  delivery_date: string | null
  total_amount: string
  currency: string
  item_count: number
}

export interface InvoiceSummary {
  found: boolean
  invoice_reference: string | null
  order_reference: string | null
  amount: string | null
  currency: string | null
  status: string | null
  issue_date: string | null
  due_date: string | null
}

export interface SupportTicketSummary {
  found: boolean
  ticket_reference: string
  customer_reference: string | null
  order_reference: string | null
  subject: string | null
  status: string | null
  priority: string | null
  untrusted_description_summary: string | null
  created_at: string | null
  updated_at: string | null
}

export interface PaginatedResponse<T> {
  items: T[]
  total: number
}
