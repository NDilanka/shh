/* Windows FDs index Blood's descriptor table, not Winsock handles. The
 * endpoint uses std.sys.Net on Windows. Reject any accidental direct call. */
int32_t blood_quic_tune_udp_fd(int32_t fd, uint32_t buf_bytes) {
    return BQ_ERR_INVALID_ARG;
}

int32_t blood_quic_udp_send_batch(int32_t fd, const bq_addr *remote, const uint8_t *buf,
                                  const uint32_t *lens, size_t count, size_t *sent_out) {
    return BQ_ERR_INVALID_ARG;
}

int32_t blood_quic_udp_recv_batch(int32_t fd, uint8_t *buf, size_t slot_stride,
                                  uint32_t *lens_out, bq_addr *addrs_out,
                                  size_t max_pkts, size_t *recv_out) {
    return BQ_ERR_INVALID_ARG;
}

int32_t blood_quic_conn_recv_udp_batch(int32_t fd, void *ptr, const bq_addr *local,
                                       uint64_t now_ns, size_t max_pkts, size_t *read_out) {
    return BQ_ERR_INVALID_ARG;
}
