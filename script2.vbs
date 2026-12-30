If Not IsObject(application) Then
   Set SapGuiAuto  = GetObject("SAPGUI")
   Set application = SapGuiAuto.GetScriptingEngine
End If
If Not IsObject(connection) Then
   Set connection = application.Children(0)
End If
If Not IsObject(session) Then
   Set session    = connection.Children(0)
End If
If IsObject(WScript) Then
   WScript.ConnectObject session,     "on"
   WScript.ConnectObject application, "on"
End If
session.findById("wnd[0]").maximize
session.findById("wnd[0]/tbar[0]/okcd").text = "/nco02"
session.findById("wnd[0]").sendVKey 0
session.findById("wnd[0]").sendVKey 0
session.findById("wnd[0]/tbar[1]/btn[6]").press
session.findById("wnd[0]/usr/tblSAPLCOMKTCTRL_0120/chkRESBD-RGEKZ[15,0]").selected = false
session.findById("wnd[0]/usr/tblSAPLCOMKTCTRL_0120/chkRESBD-RGEKZ[15,1]").selected = false
session.findById("wnd[0]/usr/tblSAPLCOMKTCTRL_0120/chkRESBD-RGEKZ[15,2]").selected = false
session.findById("wnd[0]/usr/tblSAPLCOMKTCTRL_0120/chkRESBD-RGEKZ[15,2]").setFocus
session.findById("wnd[0]").sendVKey 11
