package android.hardware.usb;
public class UsbEndpoint { final int type, dir; public UsbEndpoint(int t, int d) { type = t; dir = d; } public int getType() { return type; } public int getDirection() { return dir; } }
