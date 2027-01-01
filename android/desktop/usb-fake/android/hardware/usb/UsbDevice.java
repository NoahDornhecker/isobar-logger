package android.hardware.usb;
public class UsbDevice { public int vendor = 0x2E8A; final UsbInterface[] i; public UsbDevice(UsbInterface... i) { this.i = i; } public int getVendorId() { return vendor; } public int getInterfaceCount() { return i.length; } public UsbInterface getInterface(int k) { return i[k]; } }
