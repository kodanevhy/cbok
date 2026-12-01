from cbok.conf.schema import Option, Group
from cbok.conf import exception


DEFAULT = Group(
    name="default",
    title="Default settings",
    options=[
        Option("workspace", default="",
        help="CBoK workspace, absolutely path of CBoK parent"),
        Option("editor", default="Cursor", required=False,
        help="Editor directory containing managed projects under the workspace"),
        Option("debug", default=True,
        help="Enable debug log level. SECURITY WARNING: don't "
             "run with debug turned on in production!"),
        Option("log_dir", default="/var/log/",
        help="CBoK log directory, if you are in MacOS, it will be "
             "forced to ~/Library/Logs/"),
    ],
)

DATABASE = Group(
    name="database",
    title="Database settings",
    options=[
        Option("user", default="root", help="Database user have access to"),
        Option("password", default="", help="Database password"),
        Option("host", default="127.0.0.1", help="Database host"),
        Option("port", default=3306, help="Database port"),
    ],
)

EMAIL = Group(
    name="email",
    title="Email settings",
    options=[
        Option("host", default="", help="SMTP server host"),
        Option("port", default=25, help="SMTP server port"),
        Option("host_user", default="", help="SMTP username"),
        Option("host_password", default="", help="SMTP password"),
        Option("use_tls", default=False, help="Use SSL connection"),
        Option("from", default="", help="Who is sending the email"),
    ],
)

PROXY = Group(
    name="proxy",
    title="proxy settings",
    options=[
        Option("type", default="socks5h", help="Proxy type"),
        Option("cipher", default="aes-256-gcm", help="Encryption method"),
        Option("password", default="", help="VPS password"),
        Option("vps_server", default="", help="VPS IP or hostname"),
        Option("port", default=9646, help="VPS port"),
        Option("localhost", default="127.0.0.1", help="Proxy local host on"),
        Option("localport", default=1080, help="Proxy local port listen to"),
        Option(
            "bypass_domains",
            help="Comma or newline separated macOS system proxy bypass domains",
            required=False,
        ),
    ],
)

ALERT_ACCOUNT = Group(
    name="alert_account",
    title="alert account settings",
    options=[
        Option("google", default="",
        help="Google account, format as username, password"),
    ]
)

ALERT = Group(
    name="alert",
    title="Registered alert monitoring",
    options=[
        Option("monitor_enabled", default=False, required=False,
               help="Enable the 60-second runserver monitor gate (default false)"),
        Option("model_profile", default="", required=False,
               help="Explicit database ModelProfile key; empty disables model selection"),
        Option("detector_paths", default="", required=False,
               help="Comma-separated extra detector directories, relative to CBOK_CONF"),
    ],
)

LLM_API_KEY = Group(
    name="llm_api_key",
    title="LLM api key",
    options=[
        Option("deepseek", default="", help="API key of deepseek"),
    ]
)

ZSV = Group(
    name="zsv",
    title="zsv shared settings",
    options=[
        Option(
            "base_ref",
            help="Remote branch used as the shared ZSV base ref",
        ),
        Option(
            "sync_repos",
            default="",
            required=False,
            help="Comma-separated project:branch pairs synchronized from their upstream remote",
        ),
    ]
)

ZSV_COMPILE = Group(
    name="zsv_compile",
    title="zsv compile: remote Docker settings",
    options=[
        Option("remote_docker_host", default="tcp://172.26.50.70:2375",
        help="Remote Docker daemon used for ZSV compile"),
        # Source: zstackio/devops, jenkins/build_job_pipeline.jenkinsfile (zsvirtbin container).
        Option("remote_docker_image", default="registry.docker.zstack.io:80/buildbin:debug9-zsvirt",
        help="Docker image used for compile and Groovy tests"),
        Option("remote_docker_platform", default="linux/amd64",
        help="Docker platform for compile and Groovy tests"),
        Option("remote_docker_workdir", default="/work",
        help="Workspace root inside the remote Docker container"),
        Option("remote_docker_m2_volume", default="auto",
        help="Docker volume prefix for worktree-scoped Maven repositories; auto uses zsv-m2"),
        Option("remote_docker_min_free_gb", default="20",
        help="Minimum remote Docker root free space before creating a new worktree container"),
    ]
)

ZSV_DEPLOY = Group(
    name="zsv_deploy",
    title="zsv deployment path settings",
    options=[
        Option("remote_lib", default="/usr/local/zstack/apache-tomcat/webapps/zstack/WEB-INF/lib",
        help="Remote Tomcat WEB-INF/lib path for management-node JAR deployment"),
        Option("site_packages", default="/var/lib/zstack/virtualenv/kvm/lib/python2.7/site-packages",
        help="Remote KVM site-packages path for agent replacement"),
        Option("kvm_virtualenv", default="/var/lib/zstack/virtualenv/kvm",
        help="Remote KVM virtualenv root for agent replacement"),
        Option("backup_root", default="/var/lib/zstack/agent-replace-backup",
        help="Remote backup root for agent replacement"),
    ],
)

ALL_GROUPS = [DEFAULT, DATABASE, EMAIL, PROXY, ALERT_ACCOUNT, ALERT, LLM_API_KEY, ZSV,
              ZSV_COMPILE, ZSV_DEPLOY]


def validate_section_strict(conf):
    """
    Rules:
    1. Section missing  -> ignore all options (OK)
    2. Section present  -> all declared options must exist and be non-empty

    WARNING: You must comment out the whole section if you do not want to
             use the feature
    """
    for group in ALL_GROUPS:

        if not conf.has_section(group.name):
            return  # section not enabled, ignore options

        for opt in group.options:
            if not conf.has_option(group.name, opt.name):
                if not opt.required:
                    continue
                raise exception.ConfigValidateFailed(
                    err_msg=f"Missing option [{group.name}] {opt.name}"
                )

            value = conf.get(group.name, opt.name)
            if not value.strip() and opt.required:
                raise exception.ConfigValidateFailed(
                    err_msg=f"Empty option [{group.name}] {opt.name}"
                )
