import meshtastic.tcp_interface
iface = meshtastic.tcp_interface.TCPInterface("192.168.1.212")   # the slow part, done once
print("connected - type a message (or just press Enter) to send")
while True:
    msg = input("> ") or "hello from across the room"
    iface.sendText(msg)
    print("sent")
