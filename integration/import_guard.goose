    var missing = false;
    for imp in m.imports {
        if waot::standalone_signature(m,imp) || waot::gl_binding(m,imp).len != 0 { continue; }
        let name = wdec::mod_slice(m,imp.name_span);
        let group = wdec::mod_slice(m,imp.module_span);
        // wt_c_* is checked by the private c_binding dispatcher, which
        // rejects unknown names. Only this trusted host can import it.
        if group == "env" && (waot::process_import(name) || starts_with(name,"wt_c_")) { continue; }
        var message: u8[>..] = [];
        format(message,"unbound ",group,".",name," ");
        waot::signature_text(message,m,m.subtypes[imp.type_idx]);
        message.push(10);
        write_stderr(message);
        missing = true;
    }
    if missing { exit(4); }
