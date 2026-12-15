#include "hornet_can/socketcan.hpp"

#include <cerrno>
#include <cstring>
#include <linux/can.h>
#include <linux/can/error.h>
#include <linux/can/raw.h>
#include <net/if.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

namespace hornet_can {

SocketCan::~SocketCan() {
  close();
}

bool SocketCan::open(const std::string& interface_name, std::string& error_out) {
  close();

  const int fd = ::socket(PF_CAN, SOCK_RAW, CAN_RAW);
  if (fd < 0) {
    error_out = std::string("socket(PF_CAN): ") + std::strerror(errno);
    return false;
  }

  // Receive own messages = 0 (we don't want our own TX echoed back on RX).
  int recv_own = 0;
  ::setsockopt(fd, SOL_CAN_RAW, CAN_RAW_RECV_OWN_MSGS, &recv_own, sizeof(recv_own));

  // Enable error frame notifications so bus-off / transceiver errors are visible.
  can_err_mask_t err_mask = CAN_ERR_MASK;
  ::setsockopt(fd, SOL_CAN_RAW, CAN_RAW_ERR_FILTER, &err_mask, sizeof(err_mask));

  struct ifreq ifr {};
  std::strncpy(ifr.ifr_name, interface_name.c_str(), IFNAMSIZ - 1);
  if (::ioctl(fd, SIOCGIFINDEX, &ifr) < 0) {
    error_out = "ioctl(SIOCGIFINDEX, " + interface_name + "): " + std::strerror(errno);
    ::close(fd);
    return false;
  }

  struct sockaddr_can addr {};
  addr.can_family = AF_CAN;
  addr.can_ifindex = ifr.ifr_ifindex;

  if (::bind(fd, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) < 0) {
    error_out = "bind(" + interface_name + "): " + std::strerror(errno);
    ::close(fd);
    return false;
  }

  fd_ = fd;
  return true;
}

void SocketCan::close() {
  if (fd_ >= 0) {
    ::close(fd_);
    fd_ = -1;
  }
}

int SocketCan::recv(CanFrame& out, int timeout_ms, std::string& error_out) {
  if (fd_ < 0) {
    error_out = "socket not open";
    return -1;
  }

  struct pollfd pfd {};
  pfd.fd = fd_;
  pfd.events = POLLIN;

  const int ret = ::poll(&pfd, 1, timeout_ms);
  if (ret == 0) {
    return 0;  // timeout
  }
  if (ret < 0) {
    if (errno == EINTR) return 0;
    error_out = std::string("poll: ") + std::strerror(errno);
    return -1;
  }
  if ((pfd.revents & (POLLERR | POLLHUP | POLLNVAL)) != 0) {
    error_out = "CAN socket poll error/hangup";
    return -1;
  }

  struct can_frame raw {};
  const ssize_t nbytes = ::read(fd_, &raw, sizeof(raw));
  if (nbytes < 0) {
    if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK) return 0;
    error_out = std::string("read: ") + std::strerror(errno);
    return -1;
  }
  if (static_cast<size_t>(nbytes) != sizeof(raw)) {
    error_out = "short CAN frame read";
    return -1;
  }

  out = CanFrame{};
  out.is_error = (raw.can_id & CAN_ERR_FLAG) != 0;
  out.is_extended = (raw.can_id & CAN_EFF_FLAG) != 0;
  out.is_rtr = (raw.can_id & CAN_RTR_FLAG) != 0;
  out.id = out.is_extended ? (raw.can_id & CAN_EFF_MASK) : (raw.can_id & CAN_SFF_MASK);
  out.dlc = raw.can_dlc > 8 ? 8 : raw.can_dlc;
  std::memcpy(out.data.data(), raw.data, out.dlc);
  return 1;
}

bool SocketCan::send(const CanFrame& frame, std::string& error_out) {
  if (fd_ < 0) {
    error_out = "socket not open";
    return false;
  }

  struct can_frame raw {};
  raw.can_id = frame.id & CAN_SFF_MASK;
  raw.can_dlc = frame.dlc > 8 ? 8 : frame.dlc;
  std::memcpy(raw.data, frame.data.data(), raw.can_dlc);

  const ssize_t nbytes = ::write(fd_, &raw, sizeof(raw));
  if (nbytes != static_cast<ssize_t>(sizeof(raw))) {
    error_out = std::string("write: ") + (nbytes < 0 ? std::strerror(errno) : "short write");
    return false;
  }
  return true;
}

}  // namespace hornet_can
