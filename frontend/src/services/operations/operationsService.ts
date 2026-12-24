import type {
  CustomerSummary,
  InvoiceSummary,
  OrderSummary,
  PaginatedResponse,
  SupportTicketSummary,
} from '../../types/operations'
import { apiClient } from '../api/apiClient'

export const operationsService = {
  async listCustomers(limit = 10, offset = 0): Promise<PaginatedResponse<CustomerSummary>> {
    const response = await apiClient.get<PaginatedResponse<CustomerSummary>>(
      '/operations/customers',
      { params: { limit, offset } },
    )
    return response.data
  },

  async listOrders(limit = 10, offset = 0): Promise<PaginatedResponse<OrderSummary>> {
    const response = await apiClient.get<PaginatedResponse<OrderSummary>>('/operations/orders', {
      params: { limit, offset },
    })
    return response.data
  },

  async listInvoices(limit = 10, offset = 0): Promise<PaginatedResponse<InvoiceSummary>> {
    const response = await apiClient.get<PaginatedResponse<InvoiceSummary>>(
      '/operations/invoices',
      { params: { limit, offset } },
    )
    return response.data
  },

  async listTickets(limit = 10, offset = 0): Promise<PaginatedResponse<SupportTicketSummary>> {
    const response = await apiClient.get<PaginatedResponse<SupportTicketSummary>>(
      '/operations/tickets',
      { params: { limit, offset } },
    )
    return response.data
  },
}
