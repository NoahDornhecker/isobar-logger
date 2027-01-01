package android.hardware.usb;
public class UsbInterface { final int id, cls; final UsbEndpoint[] e; public UsbInterface(int id, int cls, UsbEndpoint... e) { this.id = id; this.cls = cls; this.e = e; }
  public int getId() { return id; } public int getInterfaceClass() { return cls; } public int getEndpointCount() { return e.length; } public UsbEndpoint getEndpoint(int i) { return e[i]; } }
