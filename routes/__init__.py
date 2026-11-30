"""routes package — register all blueprints in register_blueprints()."""

"""routes package — register all blueprints in register_blueprints()."""

def _is_mobile(ua_string):
    """Return True if the user agent string looks like a mobile browser."""
    ua = (ua_string or '').lower()
    return any(t in ua for t in ('android', 'iphone', 'ipad', 'ipod', 'mobile', 'windows phone'))




def register_blueprints(app):
    from routes.auth             import auth_bp
    from routes.two_factor_auth  import tfa_bp
    from routes.oauth            import oauth_bp
    from routes.equipment        import equipment_bp
    from routes.events           import events_bp
    from routes.crew             import crew_bp
    from routes.shifts           import shifts_bp
    from routes.cast             import cast_bp
    from routes.admin            import admin_bp
    from routes.picklist         import picklist_bp
    from routes.stage_designer   import stage_designer_bp
    from routes.profile          import profile_bp
    from routes.calendar         import calendar_bp
    from routes.rocketchat       import rocketchat_bp
    from routes.todos            import todos_bp
    from routes.hired_equipment  import hired_equipment_bp
    from routes.email_otp import email_otp_bp
    from routes.roster           import roster_bp
    from routes.event_io         import event_io_bp
    from routes.event_tasks      import event_tasks_bp
    from routes.unit_tracking    import unit_tracking_bp
    from routes.pwa              import pwa_bp
    from routes.backstage        import backstage_bp
    from routes.cases            import cases_bp
    from routes.consumables      import consumables_bp
    from routes.training         import training_bp
    from routes.scan_station     import scan_station_bp
    from routes.help             import help_bp
    from routes.show_caller      import show_caller_bp
    from routes.event_templates  import event_templates_bp
    from routes.labels           import labels_bp
    from routes.input_list       import input_list_bp
    from routes.polls            import polls_bp


    app.register_blueprint(auth_bp)
    app.register_blueprint(tfa_bp)
    app.register_blueprint(oauth_bp)
    app.register_blueprint(equipment_bp)
    app.register_blueprint(unit_tracking_bp)
    app.register_blueprint(events_bp)
    app.register_blueprint(crew_bp)
    app.register_blueprint(shifts_bp)
    app.register_blueprint(cast_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(picklist_bp)
    app.register_blueprint(stage_designer_bp)
    app.register_blueprint(profile_bp)
    app.register_blueprint(calendar_bp)
    app.register_blueprint(rocketchat_bp)
    app.register_blueprint(todos_bp)
    app.register_blueprint(hired_equipment_bp)
    app.register_blueprint(email_otp_bp)
    app.register_blueprint(roster_bp)
    app.register_blueprint(event_io_bp)
    app.register_blueprint(event_tasks_bp)
    app.register_blueprint(pwa_bp)
    app.register_blueprint(backstage_bp)
    app.register_blueprint(cases_bp)
    app.register_blueprint(consumables_bp)
    app.register_blueprint(training_bp)
    app.register_blueprint(scan_station_bp)
    app.register_blueprint(help_bp)
    app.register_blueprint(show_caller_bp)
    app.register_blueprint(event_templates_bp)
    app.register_blueprint(labels_bp)
    app.register_blueprint(input_list_bp)
    app.register_blueprint(polls_bp)
