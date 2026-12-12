"""Preflight host-registered operations without touching the input or spending an execution attempt."""
from dataclasses import dataclass
from typing import Callable


class PlanError(ValueError):
    """A structured rejection that a host may return as one correction opportunity."""
    def __init__(self, code, index, **detail):
        self.info = {"code":code,"step":index,**detail}
        super().__init__(self.info)


@dataclass(frozen=True)
class Signature:
    before: str
    after: str
    arguments: tuple[tuple[str,str], ...]


@dataclass(frozen=True)
class CompiledStep:
    operation: str
    references: tuple[tuple[str,str], ...]


def describe_interface(signatures, fields):
    """Keep plan argument names, field keys and domain roles distinct on the wire."""
    return {
        name:{"input":sig.before,"output":sig.after,
              "args":[arg for arg,_ in sig.arguments],
              "allowed_refs":{arg:sorted(key for key,role in fields.items() if role==kind)
                              for arg,kind in sig.arguments}}
        for name,sig in signatures.items()
    }


def compile_plan(recipe, signatures, fields, *, initial, terminal, limit=8):
    """Check operation shapes, value roles and dataflow. Callbacks are never invoked here."""
    if not isinstance(recipe,list) or not 1<=len(recipe)<=limit:
        raise PlanError("plan-length",None)
    current = initial
    steps = []
    for index, instruction in enumerate(recipe,1):
        if not isinstance(instruction,dict) or set(instruction)!={"op","args"}:
            raise PlanError("instruction-shape",index)
        name, args = instruction["op"],instruction["args"]
        if not isinstance(name,str) or name not in signatures:
            raise PlanError("unknown-operation",index)
        signature = signatures[name]
        if signature.before!=current:
            raise PlanError("state-type",index,expected=signature.before,actual=current,operation=name)
        required = dict(signature.arguments)
        if not isinstance(args,dict) or set(args)!=set(required):
            raise PlanError("argument-names",index,expected=sorted(required),operation=name)
        for argument, kind in required.items():
            ref = args[argument]
            role = fields.get(ref) if isinstance(ref,str) else None
            if role != kind:
                raise PlanError("field-role",index,operation=name,argument=argument,
                                expected=kind,actual=role,
                                available=sorted(key for key,value in fields.items() if value==kind))
        steps.append(CompiledStep(name,tuple((key,args[key]) for key in required)))
        current = signature.after
    if current!=terminal:
        raise PlanError("terminal-type",len(steps),expected=terminal,actual=current)
    return tuple(steps)


def execute_program(program, actions: dict[str,Callable], value, bindings):
    """Execute only the compiled references against a host-bound input and metadata snapshot."""
    for step in program:
        kwargs = {key:bindings[field] for key,field in step.references}
        value = actions[step.operation](value,**kwargs)
    return value
