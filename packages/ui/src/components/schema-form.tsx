import {SlidersHorizontalIcon} from 'lucide-react';
import {useState} from 'react';

import {Advanced, useAdvanced} from '../mode';
import {Button} from './button';
import {Field, Form, FormError, humanise, SubmitButton} from './form';
import {Input} from './input';
import {Label} from './label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from './select';
import {Switch} from './switch';

/** The subset of JSON Schema that Pydantic settings models produce. */
export interface JsonSchema {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: Array<string | number>;
  minimum?: number;
  maximum?: number;
  format?: string;
  properties?: Record<string, JsonSchema>;
  required?: string[];
  /** Shown in Advanced only; the stored value applies in both modes. */
  'x-bloom-advanced'?: boolean;
}

type Values = Record<string, unknown>;

const INPUT_TYPES: Record<string, string> = {
  uri: 'url',
  email: 'email',
  password: 'password',
};

function Control({
  id,
  schema,
  value,
  required,
  onChange,
}: {
  id: string;
  schema: JsonSchema;
  value: unknown;
  required: boolean;
  onChange: (value: unknown) => void;
}) {
  if (schema.enum) {
    return (
      <Select value={String(value ?? '')} onValueChange={onChange}>
        <SelectTrigger id={id} className="sm:max-w-xs">
          <SelectValue placeholder="Choose" />
        </SelectTrigger>
        <SelectContent>
          {schema.enum.map(option => (
            <SelectItem key={option} value={String(option)}>
              {String(option)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    );
  }
  if (schema.type === 'integer' || schema.type === 'number') {
    return (
      <Input
        id={id}
        type="number"
        className="sm:max-w-xs"
        value={value === undefined ? '' : String(value)}
        min={schema.minimum}
        max={schema.maximum}
        step={schema.type === 'integer' ? 1 : 'any'}
        required={required}
        onChange={event =>
          onChange(
            event.target.value === '' ? undefined : Number(event.target.value),
          )
        }
      />
    );
  }
  return (
    <Input
      id={id}
      type={INPUT_TYPES[schema.format ?? ''] ?? 'text'}
      value={String(value ?? '')}
      required={required}
      onChange={event => onChange(event.target.value || undefined)}
    />
  );
}

/**
 * The fields marked `x-bloom-advanced` whose stored value differs from
 * their default: what Simple still says, since it still applies.
 */
export function changedAdvanced(schema: JsonSchema, values: Values) {
  return Object.entries(schema.properties ?? {}).filter(
    ([key, property]) =>
      property['x-bloom-advanced'] &&
      values[key] !== undefined &&
      JSON.stringify(values[key]) !== JSON.stringify(property.default),
  );
}

/**
 * A settings form drawn from the JSON Schema of a module's Pydantic model:
 * strings, numbers, booleans and enums. Anything else is edited as text.
 * Fields marked `x-bloom-advanced` come last, in Advanced only; in Simple,
 * those that differ from their default are said in one row, with a reset.
 */
function SchemaForm({
  schema,
  values: initial,
  pending,
  error,
  onSubmit,
}: {
  schema: JsonSchema;
  values: Values;
  pending: boolean;
  error: Error | null;
  onSubmit: (values: Values) => void;
}) {
  const [values, setValues] = useState(initial);
  const set = (key: string, value: unknown) =>
    setValues(current => ({...current, [key]: value}));

  const advanced = useAdvanced();
  const entries = Object.entries(schema.properties ?? {});
  const basic = entries.filter(([, property]) => !property['x-bloom-advanced']);
  const extra = entries.filter(([, property]) => property['x-bloom-advanced']);
  const changed = changedAdvanced(schema, initial);

  function resetChanged() {
    const next = {...values};
    for (const [key, property] of changed) next[key] = property.default;
    setValues(next);
    onSubmit(next);
  }

  const field = ([key, property]: [string, JsonSchema]) => {
    const label = property.title ?? humanise(key);
    const value = values[key] ?? property.default;
    if (property.type === 'boolean') {
      return (
        <div key={key} className="flex items-start justify-between gap-6">
          <div className="space-y-1.5">
            <Label htmlFor={key}>{label}</Label>
            {property.description && (
              <p className="text-caption text-muted-foreground">
                {property.description}
              </p>
            )}
          </div>
          <Switch
            id={key}
            checked={Boolean(value)}
            onCheckedChange={checked => set(key, checked)}
          />
        </div>
      );
    }
    return (
      <Field key={key} label={label} hint={property.description}>
        {id => (
          <Control
            id={id}
            schema={property}
            value={value}
            required={schema.required?.includes(key) ?? false}
            onChange={next => set(key, next)}
          />
        )}
      </Field>
    );
  };

  return (
    <Form
      className="flex flex-col gap-7"
      onSubmit={event => {
        event.preventDefault();
        onSubmit(values);
      }}
    >
      {basic.map(field)}
      {extra.length > 0 && (
        <Advanced
          fallback={
            changed.length > 0 && (
              <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-muted-foreground">
                <SlidersHorizontalIcon className="size-4 shrink-0" />
                <p className="min-w-0 flex-1">
                  {changed.length === 1
                    ? '1 advanced setting is changed'
                    : `${changed.length} advanced settings are changed`}
                </p>
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  disabled={pending}
                  onClick={resetChanged}
                >
                  Reset
                </Button>
              </div>
            )
          }
        >
          <hr />
          {extra.map(field)}
        </Advanced>
      )}
      <FormError error={error} />
      {(advanced || basic.length > 0) && (
        <SubmitButton pending={pending} className="self-start">
          Save settings
        </SubmitButton>
      )}
    </Form>
  );
}

export {SchemaForm};
